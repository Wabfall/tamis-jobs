"""Three-stage scoring: stages 2 and 3, and what links them.

Stage 1 (`LLMClient.annotate_job`) reads an offer's facts once for everyone.
Here, for each user:

- stage 2, free: `hard_filter` sets aside what their criteria refuse,
  `prescore` approximates growth, stack and passion with an explicit
  formula and assembles the score with `scorer._assemble`, the long-standing
  formula, with THEIR scales;
- stage 3, paid: `refine` asks the model for the real axes, by decreasing
  pre-score, above `refine_threshold` and within their budget.

Scores go to `user_job_scores`, through `UserScores`.
"""
import copy
import dataclasses
import json
import logging
import re
from datetime import datetime, timezone

from src import budget, llm_usage, places, search_plan, user_prefs
from src.database import _STILL_OPEN, _still_open_params
from src.i18n import user_language
from src.users import OWNER_USER_ID
from src.esn import is_esn, text_is_esn
from src.llm import Annotation, Refinement, ScoreResult, _fold_label, tech_key
from src.models import Verdict
from src import commute
from src.preferences import _fold, levels_of
from src.scorer import (_assemble, apply_salary_estimate, assemble_lines, estimate_net_delta,
                        housing_difficulty_for, housing_score, is_mission,
                        money_score)

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def apply_annotation(job, annotation: Annotation, finance,
                     salary_bias: dict[str, float] | None = None,
                     esn_names=()) -> None:
    """Writes stage 1's facts onto the offer, in place. No score.

    The counterpart of `apply_score` for the new path. The salary follows
    exactly the same rule (`apply_salary_estimate`); money and housing are
    computed here because they only depend on the cost table, shared by all;
    the axes and the total are per user.
    """
    apply_salary_estimate(job, annotation.salary_min_eur,
                          annotation.salary_max_eur,
                          annotation.salary_confidence, salary_bias)
    # The only two `jobs` columns computed with the SHARED finance settings and
    # not a user's (amendment no. 2, point 14): they are shared and serve
    # display. The disposable income that counts in a score is everyone's own,
    # and lives in `user_job_scores.axes`.
    job.net_delta_eur = estimate_net_delta(job, finance)
    job.housing_difficulty, job.housing_note = housing_difficulty_for(job, finance)

    job.summary = annotation.summary
    job.risks = list(annotation.risks)
    job.summary_en = annotation.summary_en or None
    job.risks_en = list(annotation.risks_en)
    job.language_required = annotation.language_required
    job.role_family = annotation.role_family
    job.years_required = annotation.years_required
    job.onsite_days_per_week = annotation.onsite_days_per_week
    job.sectors = list(annotation.sectors)
    job.technologies = list(annotation.technologies)
    # The consultancy regex, with config.yml's list of names, once and for all:
    # `hard_filter` only knows the offer and the criteria.
    job.esn = is_esn(job.company, job.description, list(esn_names))


# The form says "cdi" and "freelance", the offer "permanent" and "contractor".
# `to_scoring` already translates; accepting both here keeps a caller who
# builds a ScoringPrefs by hand from excluding everything.
_CONTRACT_KINDS = {
    "cdi": "permanent", "permanent": "permanent",
    "freelance": "contractor", "contractor": "contractor",
}


def _zone_reason(job, sp) -> str | None:
    """The location reason for which the offer is set aside, or None.

    `zone:remote`: it names no place and the user refuses those offers.
    `zone:<place>`: the most precise zone covering it is excluded
    (`places.zone_match`). `zone:hors_zones`: no zone covers it and the user
    only wants their zones. Without zones (`preferences.zones` None, the
    `config.yml` path), only the fate of offers without a location plays.
    """
    if places.job_place(job) is None:
        return "zone:remote" if getattr(sp, "remote", "accepted") == "refused" \
            else None
    zones = getattr(sp.preferences, "zones", None)
    if zones is None:
        return None
    zone = places.zone_match(job, zones)
    if zone is not None and zone.get("excluded"):
        return f"zone:{zone['place']}"
    # A zone accepting only some work modes: an offer in another mode is set
    # aside; an offer saying nothing of its mode is given the benefit.
    if zone is not None and zone.get("modes"):
        mode = _job_mode(job)
        if mode is not None and mode not in zone["modes"]:
            return f"zone:{mode}:{zone['place']}"
    if zone is None and getattr(sp, "zones_only", False):
        return "zone:hors_zones"
    return None


def _job_mode(job) -> str | None:
    """The offer's work mode when it says one: its field, else its days."""
    mode = getattr(job, "work_mode", None)
    if mode in ("onsite", "hybrid", "remote"):
        return mode
    days = getattr(job, "onsite_days_per_week", None)
    if days is None:
        return None
    return "remote" if days == 0 else "onsite" if days >= 5 else "hybrid"


def _blocked_company(company: str, blocked) -> str | None:
    """The matching blocked name, as whole words: "acme" blocks "Acme France",
    not "Acmeo"."""
    folded_company = f" {' '.join(_fold(company or '').split())} "
    for blocked_name in blocked or []:
        if f" {' '.join(_fold(blocked_name).split())} " in folded_company:
            return blocked_name
    return None


def _excluded_title_word(title: str, words) -> str | None:
    """The excluded word the title carries, as a whole word ("intern" does not
    reject "international")."""
    folded = _fold(title or "")
    for word in words or []:
        if re.search(rf"\b{re.escape(_fold(word))}\b", folded):
            return word
    return None


def hard_filter(job, sp) -> str | None:
    """The reason for which this user does not want this offer, or None.

    Pure: no database, no model. An unknown fact never excludes — a None
    family, a None language —, the same doctrine as the scorer: an ad's silence
    is not a refusal.

    It is here, and no longer in `filters.passes_mandatory_filters`, that a
    consultancy for a permanent job is judged (amendment no. 2, point 15): the
    rule is a preference, and it differs from one account to another. The
    reasons keep `Job.contract`'s vocabulary — `esn:permanent`,
    `esn:contractor` —, so that `/reconsider esn` keeps naming them.
    """
    nothing = getattr(sp, "wants_nothing", None)
    if nothing:
        return nothing
    family = (job.role_family or "").lower()
    if family and family in {f.lower() for f in sp.excluded_role_families}:
        return f"famille:{family}"

    # Unknown country: nothing to say, the same doctrine as the family.
    country_codes = getattr(sp, "countries", None)
    if country_codes and job.country and job.country not in country_codes:
        return f"pays:{job.country}"

    # "Stage ou alternance" is set aside only if both levels are excluded.
    levels = levels_of(job)
    excluded_levels = getattr(sp, "excluded_levels", ())
    if levels and all(level in excluded_levels for level in levels):
        return f"niveau:{levels[0]}"

    if job.country in getattr(sp, "remote_countries", ()):
        # The old `remote` boolean also describes partial remote at some sources.
        # Only an explicit mode, zero on-site days or full-remote wording is proof.
        from types import SimpleNamespace
        from src.workmode import detect_work_mode
        days = getattr(job, "onsite_days_per_week", None)
        mode = detect_work_mode(SimpleNamespace(
            work_mode=getattr(job, "work_mode", None), remote=False,
            description=f"{job.title or ''}\n{job.description or ''}"))
        if mode in {"onsite", "hybrid"} or (days is not None and days > 0) \
                or (days != 0 and mode != "remote"):
            return f"remote:{job.country}"

    word = _excluded_title_word(job.title, getattr(sp, "title_exclude", None))
    if word:
        return f"titre:{word}"

    blocked_company = _blocked_company(job.company, getattr(sp, "companies_blocked", None))
    if blocked_company:
        return f"entreprise:{blocked_company}"

    mission = is_mission(job)
    kind = "contractor" if mission else "permanent"
    allowed = {_CONTRACT_KINDS.get(str(c).lower(), str(c).lower())
               for c in sp.contracts}
    if allowed and kind not in allowed:
        return f"contrat:{kind}"

    esn = job.esn if job.esn is not None else text_is_esn(job.description)
    if esn and not (sp.esn_ok_freelance if mission else sp.esn_ok_cdi):
        return f"esn:{kind}"

    zone = _zone_reason(job, sp)
    if zone:
        return zone

    required_language = (job.language_required or "").lower()
    spoken = {code.lower() for code in sp.languages}
    if spoken and required_language and required_language not in spoken:
        return f"langue:{required_language}"

    return None


# --- approximating the three axes, without a model ---------------------------
# See the table in batch 4's plan: every constant is justified there.
_GROWTH_BASE = 30
_GROWTH_FAMILY = 40
_GROWTH_PER_WANTED_TECH = 10
_GROWTH_WANTED_CAP = 30
_STACK_UNKNOWN = 50
_WANTED_WEIGHT = 0.5
# 16 points per degree of importance (0 to 5): 80 at most.
_PASSION_PER_POINT = 16
# Beyond the experience plus three years, the offer is a stretch.
_STRETCH_YEARS = 3


def _tech_keys(names) -> set[str]:
    return {key for key in (tech_key(n) for n in (names or [])) if key}


def wanted_families(sp) -> set[str]:
    """The wanted families, read back from the scale batch 3 derives from them.

    `to_scoring` translates "wanted families" into a penalty of 0 and the
    others into a positive penalty; an empty scale means "no preference".
    """
    penalty = getattr(sp.preferences, "role_penalty", None) or {}
    return {family.lower() for family, points in penalty.items() if points == 0}


def family_fit(job, sp) -> float:
    """1 for a wanted family, 0 for another, 0.5 when unknown."""
    wanted = wanted_families(sp)
    family = (job.role_family or "").lower()
    if not wanted or not family:
        return 0.5
    if family in wanted:
        return 1.0
    return 0.5 if family == "autre" else 0.0


def approx_growth(job, sp) -> int:
    wanted_hits = len(_tech_keys(job.technologies) & _tech_keys(sp.stack_wanted))
    points = (_GROWTH_BASE
              + round(_GROWTH_FAMILY * family_fit(job, sp))
              + min(_GROWTH_WANTED_CAP, _GROWTH_PER_WANTED_TECH * wanted_hits))
    return max(0, min(100, points))


def approx_stack(job, sp) -> int:
    techs = _tech_keys(job.technologies)
    if not techs:
        return _STACK_UNKNOWN
    known = _tech_keys(sp.stack_known)
    wanted = _tech_keys(sp.stack_wanted) - known
    covered = len(techs & known) + _WANTED_WEIGHT * len(techs & wanted)
    return max(0, min(100, round(100 * covered / len(techs))))


def approx_passion(job, sp) -> int:
    """The strongest sector link, weighted by the declared importance.

    A link, not an intensity: only the model knows whether the employer is "a
    major player", hence the cap at 80. The keys entered in the form are folded
    like the closed vocabulary ("jeu vidéo" -> "jeu_video").
    """
    sectors = {_fold_label(s) for s in (job.sectors or [])}
    importance = max(
        (int(points) for name, points in (sp.passion_sectors or {}).items()
         if _fold_label(name) in sectors),
        default=0,
    )
    return max(0, min(100, _PASSION_PER_POINT * importance))


def approx_seniority(job, sp) -> str:
    """"under" when the offer requires clearly more than the declared
    experience.

    A silence of the ad or of the form is "match": it costs nothing, the same
    doctrine as everywhere else. 0 is the form's silence (the default, which
    every new account has): read as "0 years", it cost -12 to every offer
    asking for 3 years or more. `effective_seniority` still corrects the
    clear-cut titles (staff, lead...) in `_assemble`.
    """
    if job.years_required is None or not sp.years_experience:
        return "match"
    if job.years_required >= sp.years_experience + _STRETCH_YEARS:
        return "under"
    return "match"


def scoring_weights(sp) -> dict[str, int]:
    """The weights the base averages, without passion when nothing feeds it.

    An account that declares no passion sector and writes no background gives
    the model nothing to judge passion on: it then answered 100 (or the
    prescore 0) for every offer, and a fifth of the score said nothing — the
    top of one account was all 100s (2026-11-30 users audit). The axis is
    then left out and the other weights renormalised, as for an unknown pay.
    """
    weights = dict(sp.weights)
    declared = any(int(points or 0) for points in (sp.passion_sectors or {}).values())
    if not declared and not user_prefs.profile_background(sp).strip() \
            and any(w for k, w in weights.items() if k != "passion"):
        weights["passion"] = 0
    return weights


def _compose(job, sp, growth: int, stack: int, passion: int,
             seniority_fit: str, money, housing) -> int:
    """`_assemble`, the long-standing formula, with the user's scales.

    On a copy: `paris_ladder_points` reads `job.score_passion`, which must
    therefore be set, and the shared offer must carry nobody's axis.
    """
    scored = copy.copy(job)
    scored.score_passion = passion
    result = ScoreResult(growth=growth, passion=passion, stack=stack,
                         summary=job.summary or "",
                         language_required=job.language_required or "en",
                         seniority_fit=seniority_fit)
    return _assemble(scored, result, money, housing, scoring_weights(sp),
                     sp.seniority_penalty, sp.tier_bonus, sp.mission_terms,
                     sp.work_mode_penalty, sp.preferences)


def explain(job, sp, finance, axes: dict) -> dict:
    """"Why this score?": the receipt of this user's score on this offer.

    Replays `_compose` on the stored axes (the refined ones when stage 3 ran),
    with today's scales and money: `total` is what a rescore would write,
    which is the stored score unless the expectations changed in between.
    Returns {"total", "lines": [{"key", "points"}], "axes"}; the lines add up
    to the total (see `scorer.assemble_lines`).
    """
    money, housing = _money_and_housing(job, finance, sp)
    growth = axes.get("growth", job.score_growth)
    stack = axes.get("stack", job.score_stack)
    passion = axes.get("passion", job.score_passion)
    if growth is None or stack is None or passion is None:
        return {"total": None, "lines": [], "axes": {}}
    scored = copy.copy(job)
    scored.score_passion = passion
    result = ScoreResult(growth=growth, passion=passion, stack=stack,
                         summary=job.summary or "",
                         language_required=job.language_required or "en",
                         seniority_fit=axes.get("seniority_fit") or "match")
    weights = scoring_weights(sp)
    total, lines = assemble_lines(
        scored, result, money, housing, weights, sp.seniority_penalty,
        sp.tier_bonus, sp.mission_terms, sp.work_mode_penalty, sp.preferences)
    known = {"growth": growth, "stack": stack, "passion": passion,
             "money": money, "housing": housing}
    return {
        "total": total,
        "lines": [{"key": key, "points": points} for key, points in lines],
        # The weights the base averaged, so the page can say "growth 80 × 3".
        "axes": {key: {"value": value, "weight": weights.get(key, 0)}
                 for key, value in known.items()
                 if value is not None and weights.get(key)},
    }


def personal_finance(finance, sp):
    """The shared finance settings, with this user's declared situation.

    Only three fields (amendment no. 2, point 14): the current net income, the
    reference city and the residence chosen for remote work. They are the only
    ones `estimate_net_delta` and `housing_difficulty_for` read as "today, for
    them". The cost table, the exchange rates and the freelance parameters stay
    shared: they are market facts.

    A `replace` rather than a per-user `FinanceConfig` in the database: the
    scorer keeps receiving exactly the type it expects, and nothing changes for
    account no. 1.
    """
    return dataclasses.replace(
        finance,
        current_net_monthly=sp.current_net_monthly,
        baseline_city=sp.baseline_city,
        remote_residence_city=sp.remote_residence_city,
    )


def _money_and_housing(job, finance, sp) -> tuple[int | None, int | None]:
    """Money, and the place axis: the commute from the reader's home once a
    home is set (`commute`), else the city's housing difficulty as before."""
    personal = personal_finance(finance, sp)
    money = money_score(estimate_net_delta(job, personal))
    home = getattr(sp, "home_place", None)
    if home:
        return money, commute.score(job, home, getattr(sp, "commute_max_minutes", None))
    housing = housing_score(housing_difficulty_for(job, personal)[0])
    return money, housing


def prescore(job, sp, finance) -> tuple[int, dict]:
    """Stage 2: (score, axes) without a model call. Pure, the offer is
    untouched."""
    growth = approx_growth(job, sp)
    stack = approx_stack(job, sp)
    passion = approx_passion(job, sp)
    seniority = approx_seniority(job, sp)
    money, housing = _money_and_housing(job, finance, sp)
    score = _compose(job, sp, growth, stack, passion, seniority, money, housing)
    return score, {"growth": growth, "stack": stack, "passion": passion,
                   "money": money, "housing": housing, "seniority_fit": seniority}


def compose_refined(job, sp, stage2_axes: dict,
                    refinement: Refinement) -> tuple[int, dict]:
    """The score of a refined offer: the model's axes, stage 2's money.

    Without `finance`: money and housing come from the axes already computed at
    stage 2, which leaves `refine` with the contract's signature.
    """
    axes = {**stage2_axes,
            "growth": refinement.growth, "stack": refinement.stack,
            "passion": refinement.passion,
            "seniority_fit": refinement.seniority_fit,
            "missing_skills": list(refinement.missing_skills),
            "risks": list(refinement.risks)}
    score = _compose(job, sp, refinement.growth, refinement.stack,
                     refinement.passion, refinement.seniority_fit,
                     stage2_axes.get("money"), stage2_axes.get("housing"))
    return score, axes


def recompose(job, sp, finance, axes: dict) -> tuple[int, dict]:
    """Replays the formula on already refined axes: zero model calls.

    What saving the form does to already refined offers: their LLM axes stay,
    only the scales and the money change.
    """
    money, housing = _money_and_housing(job, finance, sp)
    new_axes = {**axes, "money": money, "housing": housing}
    score = _compose(job, sp, axes["growth"], axes["stack"], axes["passion"],
                     axes.get("seniority_fit") or "match", money, housing)
    return score, new_axes


def refine_profile(sp) -> str:
    """The profile stage 3 reads: the free text, plus what the form declares
    and the text may leave out.

    The prompt judges passion on "the interests the profile declares": a person
    who chose their sectors on the page without writing anything in the free
    profile would have had 0 everywhere. Target levels and liked companies
    follow, for the same reason. Nothing is added when nothing is declared.
    """
    lines = []
    if sp.years_experience:
        lines.append(f"Years of experience: {sp.years_experience}")
    passions = [f"{name} ({points}/5)" for name, points
                in sorted((sp.passion_sectors or {}).items(),
                          key=lambda item: (-item[1], item[0])) if points]
    if passions:
        lines.append("Passion sectors: " + ", ".join(passions))
    levels = getattr(sp.preferences, "levels", None) or sp.levels
    if levels:
        lines.append("Target levels: " + ", ".join(levels))
    liked = getattr(sp.preferences, "companies_liked", None) or sp.companies_liked
    if liked:
        lines.append("Liked companies: " + ", ".join(sorted(liked)))
    for stack, label in (("stack_known", "Current tech stack"), ("stack_wanted", "Target tech stack")):
        values = getattr(sp, stack, ())
        skill_levels = getattr(sp, stack + "_levels", {})
        if values:
            lines.append(label + ": " + ", ".join(
                f"{value} ({skill_levels[value]})" if value in skill_levels else value
                for value in values))
    background = user_prefs.profile_background(sp)
    if not lines:
        return background
    declared = ("Declared in their expectations:\n"
                + "\n".join(f"- {line}" for line in lines))
    return f"{background}\n\n{declared}" if background else declared


def load_scoring_prefs(db, user_id: int):
    """This user's scales, as their form states them."""
    return user_prefs.to_scoring(user_prefs.load(db, user_id))


def esn_cdi_tolerated(db) -> bool:
    """True if at least one served account accepts consultancies for permanent
    jobs.

    Read once per cycle and passed to the collection filter: reading it again
    per offer would cost a read of every account's criteria for each of the few
    thousand ads of a cycle.
    """
    from src.users import UserRepository  # late import: module cycle

    return any(load_scoring_prefs(db, user.id).esn_ok_cdi
               for user in user_prefs.served(db,
                                             UserRepository(db).list_active()))


_GATE_MARKER_KEY = "gate:reopened_for"


def reopen_gate_if_wishes_changed(db, users) -> int:
    """Forgets the gate's refusals when who-wants-what has changed.

    A refusal froze the preferences of the day, and the cycle tests `exists`
    before filtering: a role added since would only reach jobs not collected
    yet. The marker is what the gate depends on, the latest save of the active
    accounts and the accounts themselves (one switched on or off counts), kept
    in `state`. Called by the cycle right before it reads the preferences, in
    its own coroutine: a form saved during a cycle only changes the marker, and
    the next cycle reopens, so a snapshot read before the save can never freeze
    the refusals again. Re-filtering is local; only the jobs that now pass cost
    an annotation, under the budgets.
    """
    saves = [user_prefs.saved_at(db, user.id) or "" for user in users]
    marker = "%s|%s" % (max(saves, default=""),
                        ",".join(str(i) for i in sorted(u.id for u in users)))
    if db.get_state(_GATE_MARKER_KEY, default="\0") == marker:
        return 0
    forgotten = db.forget_rule_rejections("gate")
    db.set_state(_GATE_MARKER_KEY, marker)
    if forgotten:
        logger.info("gate: %d refusal(s) re-opened after a change of "
                    "preferences", forgotten)
    return forgotten


def annotation_accounts(db, users) -> list[tuple]:
    """(account, scales) of the active accounts, read ONCE per cycle.

    Used to know, before paying for stage 1, who wants the offer: reading
    everyone's criteria again for each ad would cost as many reads as there are
    ads in the cycle.
    """
    return [(user, load_scoring_prefs(db, user.id))
            for user in users if user.is_active]


def pre_llm_reason(job, sp) -> str | None:
    """The reason for which this account does not want an offer not annotated
    yet, or None: the pre-LLM gate (batch 5 of open expectations).

    The title must name one of its jobs (`search_plan.title_wanted`), then
    `hard_filter` judges what can be checked without a model — country,
    excluded words, blocked company, contract, consultancy, zones. A family or
    a language still unknown never excludes.
    """
    nothing = getattr(sp, "wants_nothing", None)
    if nothing:
        return nothing
    if not search_plan.title_wanted(job.title, sp):
        return "metier"
    return hard_filter(job, sp)


def annotation_takers(job, accounts) -> list:
    """The accounts whose pre-LLM gate lets the offer through: those for whom
    it is annotated, and who pay for its annotation."""
    return [user for user, sp in accounts if pre_llm_reason(job, sp) is None]


def gate_reason(job, accounts) -> str:
    """The reason recorded when no account wants the offer: that of the first
    account (no. 1 first), prefixed `gate:` so that `/reconsider gate` can
    judge everything again after a change of expectations."""
    for _, sp in accounts:
        reason = pre_llm_reason(job, sp)
        if reason is not None:
            return f"gate:{reason}"
    return "gate:aucun_compte"


# The columns of user_job_scores, prefixed so as not to collide with those of
# `jobs.*` (`score` exists on both sides).
_PERSONAL_COLUMNS = (
    "u.excluded AS u_excluded, u.prescore AS u_prescore, u.score AS u_score, "
    "u.axes AS u_axes, u.refined_at AS u_refined_at, "
    "u.notified_at AS u_notified_at"
)


def _decode(row, prefix: str = "") -> dict:
    """A user_job_scores row, in the amendment's shape (point 11).

    `score`, `prescore`, `axes` already decoded from JSON (an empty dict rather
    than None, so that callers need not test), and `refined` as a boolean.
    Added to them: `excluded`, `refined_at` and `notified_at`, which stages 2
    and 3 need.
    """
    axes = row[f"{prefix}axes"]
    refined_at = row[f"{prefix}refined_at"]
    return {
        "score": row[f"{prefix}score"],
        "prescore": row[f"{prefix}prescore"],
        "axes": json.loads(axes) if axes else {},
        "refined": refined_at is not None,
        "excluded": row[f"{prefix}excluded"],
        "refined_at": refined_at,
        "notified_at": row[f"{prefix}notified_at"],
    }


class UserScores:
    """The `user_job_scores` repository.

    Goes through `Database`'s connection (`_conn`, which replays the foreign
    keys pragma) and its row reading (`_row_to_job`): an offer read here is the
    same as everywhere else, only its score changes.
    """

    def __init__(self, db):
        self._db = db

    def _open_params(self) -> tuple:
        return _still_open_params(listing_max_days=self._db._listing_max_days)

    def upsert(self, user_id: int, job_id: str, *, excluded, prescore, score,
               axes, refined_at, notified_at=None) -> None:
        """Writes a row. An update never touches `notified_at`.

        `notified_at` only counts at creation: it is what tells an offer that
        arrived as new (None, so alertable) from the stock already there when
        the user joined the tool.
        """
        with self._db._conn() as conn:
            conn.execute(
                """INSERT INTO user_job_scores
                       (user_id, job_id, excluded, prescore, score, axes,
                        refined_at, notified_at)
                   VALUES (?,?,?,?,?,?,?,?)
                   ON CONFLICT(user_id, job_id) DO UPDATE SET
                       "excluded" = excluded."excluded",
                       prescore = excluded.prescore,
                       score = excluded.score,
                       axes = excluded.axes,
                       refined_at = excluded.refined_at""",
                (user_id, job_id, excluded, prescore, score,
                 None if axes is None else json.dumps(axes),
                 refined_at, notified_at),
            )

    def rows(self, user_id: int) -> dict[str, dict]:
        with self._db._conn() as conn:
            found = conn.execute(
                "SELECT * FROM user_job_scores WHERE user_id = ?", (user_id,)
            ).fetchall()
        return {r["job_id"]: _decode(r) for r in found}

    def _personal(self, row):
        """The offer, carrying THIS user's score and axes."""
        job = self._db._row_to_job(row)
        info = _decode(row, "u_")
        axes = info["axes"] or {}
        job.score = info["score"]
        job.score_growth = axes.get("growth", job.score_growth)
        job.score_stack = axes.get("stack", job.score_stack)
        job.score_passion = axes.get("passion", job.score_passion)
        job.score_money = axes.get("money", job.score_money)
        job.score_housing = axes.get("housing", job.score_housing)
        if axes.get("seniority_fit"):
            job.seniority_fit = axes["seniority_fit"]
        if "missing_skills" in axes:
            job.missing_skills = axes["missing_skills"]
        if "risks" in axes:
            # Refined risks are this user's, already in their language.
            job.risks = axes["risks"]
            job.risks_en = axes["risks"]
        return job, info

    def _ranked(self, user_id: int, extra: str = "", params: tuple = (),
                limit: int | None = None) -> list:
        sql = f"""SELECT jobs.*, {_PERSONAL_COLUMNS}
                  FROM user_job_scores u JOIN jobs ON jobs.id = u.job_id
                  WHERE u.user_id = ? AND u.excluded IS NULL
                    AND u.score IS NOT NULL
                    AND jobs.filter_reason IS NULL AND {_STILL_OPEN} {extra}
                  ORDER BY u.score DESC, jobs.id"""
        args = (user_id, *self._open_params(), *params)
        if limit is not None:
            sql += " LIMIT ?"
            args += (limit,)
        with self._db._conn() as conn:
            found = conn.execute(sql, args).fetchall()
        return [self._personal(r) for r in found]

    def one(self, user_id: int, job_id: str):
        """(offer as this user sees it, decoded row), or None if this user
        has no row for it. Unlike the ranked lists, an excluded or expired
        offer is returned too: the panel may show any offer the page knows.
        """
        with self._db._conn() as conn:
            row = conn.execute(
                f"""SELECT jobs.*, {_PERSONAL_COLUMNS}
                    FROM user_job_scores u JOIN jobs ON jobs.id = u.job_id
                    WHERE u.user_id = ? AND u.job_id = ?""",
                (user_id, job_id)).fetchone()
        return None if row is None else self._personal(row)

    def top(self, user_id: int, *, limit: int, min_score=None):
        if min_score is None:
            return self._ranked(user_id, limit=limit)
        return self._ranked(user_id, "AND u.score >= ?", (min_score,), limit)

    def pending_alerts(self, user_id: int, threshold: int):
        """Not notified yet, above `threshold`, best first: the stock of the
        alerts and of the digest.

        An offer this account already judged is no news: rated 1-2 ("down",
        on the board or by a 👎) or already applied to, it never comes back.
        """
        return self._ranked(
            user_id,
            """AND u.score >= ? AND u.notified_at IS NULL
               AND NOT EXISTS (SELECT 1 FROM feedback f
                               WHERE f.user_id = u.user_id
                                 AND f.job_id = u.job_id AND f.vote = 'down')
               AND NOT EXISTS (SELECT 1 FROM applications a
                               WHERE a.user_id = u.user_id
                                 AND a.job_id = u.job_id)""",
            (threshold,))

    def mark_notified(self, user_id: int, job_ids) -> None:
        with self._db._conn() as conn:
            conn.executemany(
                "UPDATE user_job_scores SET notified_at = ? "
                "WHERE user_id = ? AND job_id = ?",
                [(_now(), user_id, job_id) for job_id in job_ids],
            )

    def mirror_to_jobs(self, user_id: int, job_ids=None) -> int:
        """Copies `user_id`'s score into `jobs.score`. Returns the number of
        offers.

        The digest, /top, /search and the alert read `jobs.score` until batch
        5; the owner's mirror keeps them right after the switch. An offer
        excluded for them gets NULL there and leaves those lists.

        Axes are only written where they are empty (COALESCE): the old prompt's
        stay on the stock, and going back to the old path only needs /rescore
        again.
        """
        wanted = None if job_ids is None else set(job_ids)
        count = 0
        with self._db._conn() as conn:
            found = conn.execute(
                "SELECT job_id, excluded, score, axes FROM user_job_scores "
                "WHERE user_id = ?", (user_id,)
            ).fetchall()
            for row in found:
                if wanted is not None and row["job_id"] not in wanted:
                    continue
                axes = json.loads(row["axes"]) if row["axes"] else {}
                conn.execute(
                    """UPDATE jobs SET score = ?,
                           score_growth = COALESCE(score_growth, ?),
                           score_stack = COALESCE(score_stack, ?),
                           score_passion = COALESCE(score_passion, ?),
                           score_money = COALESCE(score_money, ?),
                           score_housing = COALESCE(score_housing, ?),
                           seniority_fit = COALESCE(seniority_fit, ?)
                       WHERE id = ?""",
                    (None if row["excluded"] else row["score"],
                     axes.get("growth"), axes.get("stack"), axes.get("passion"),
                     axes.get("money"), axes.get("housing"),
                     axes.get("seniority_fit"), row["job_id"]),
                )
                count += 1
        return count

    def board(self, user_id: int) -> list[tuple]:
        """This user's board: their scores, their verdicts, their statuses.

        The shape of `Database.get_board` — (Job, Verdict, status) —, so that
        `board_row` and the page have nothing to learn. The offers they
        excluded are not in it: a data engineer has no business sorting analyst
        offers their criteria refuse.
        """
        with self._db._conn() as conn:
            found = conn.execute(
                f"""SELECT jobs.*, {_PERSONAL_COLUMNS},
                           f.vote AS vote, f.reasons AS reasons,
                           f.rating AS rating, f.comment AS comment,
                           a.status AS status
                    FROM user_job_scores u JOIN jobs ON jobs.id = u.job_id
                    LEFT JOIN feedback f
                           ON f.job_id = jobs.id AND f.user_id = u.user_id
                    LEFT JOIN applications a
                           ON a.job_id = jobs.id AND a.user_id = u.user_id
                    WHERE u.user_id = ?
                      AND ((u.excluded IS NULL AND u.score IS NOT NULL)
                           OR jobs.added_by = u.user_id)
                      AND jobs.filter_reason IS NULL
                      AND ({_STILL_OPEN} OR a.job_id IS NOT NULL
                           OR jobs.added_by = u.user_id)
                    ORDER BY u.score DESC, jobs.id""",
                (user_id, *self._open_params()),
            ).fetchall()
        return [
            (self._personal(r)[0],
             Verdict(r["rating"], r["vote"],
                     json.loads(r["reasons"]) if r["reasons"] else [],
                     r["comment"]),
             r["status"])
            for r in found
        ]


def judge(job, sp, finance, before: dict | None = None) -> dict:
    """Stage 2 for one offer: what `score_jobs` would write, without writing
    it.

    `before` is the row already in the database for this user, or None. An
    already refined offer keeps its LLM axes and only recomposes its score. An
    excluded offer keeps its own too, so that a loosened criterion does not
    make one pay again for what was already paid.

    Shared by `score_jobs` and `preview`: the form's preview shows exactly what
    saving would produce.
    """
    kept_axes = before["axes"] if before else None
    kept_refined = before["refined_at"] if before else None
    reason = hard_filter(job, sp)
    if reason is not None:
        return {"excluded": reason, "prescore": None, "score": None,
                "axes": kept_axes, "refined_at": kept_refined}
    pre, pre_axes = prescore(job, sp, finance)
    if kept_refined and kept_axes:
        score, axes = recompose(job, sp, finance, kept_axes)
    else:
        score, axes, kept_refined = pre, pre_axes, None
    return {"excluded": None, "prescore": pre, "score": score, "axes": axes,
            "refined_at": kept_refined}


def score_jobs(db, user_id: int, sp, finance, jobs, *, new: bool) -> int:
    """Stage 2 on `jobs` for one user. Returns the number of rows written.

    `new` says whether these offers arrive now (the cycle) or were already
    there (rescore, backfill): only the former are born alertable.
    """
    scores = UserScores(db)
    existing = scores.rows(user_id)
    notified_at = None if new else _now()
    written = 0
    for job in jobs:
        scores.upsert(user_id, job.id, notified_at=notified_at,
                      **judge(job, sp, finance, existing.get(job.id)))
        written += 1
    return written


# The best offers the preview shows.
PREVIEW_TOP = 5


def preview(db, user_id: int, sp, finance, *, digest_threshold: int,
            alert_threshold: int, top: int = PREVIEW_TOP) -> dict:
    """What criteria not saved yet would give on the stock.

    Zero writes, zero model calls: stage 2 (`judge`) on the open stock, with
    this user's already refined axes. Returns the counts (offers judged, kept,
    above the digest and the alert), the exclusion reasons by kind (`titre`,
    `zone`...) and the `top` best ones.
    """
    jobs = db.get_open_retained_jobs(visible_to=user_id)
    existing = UserScores(db).rows(user_id)
    kept, excluded = [], {}
    for job in jobs:
        verdict = judge(job, sp, finance, existing.get(job.id))
        if verdict["excluded"] is not None:
            kind = verdict["excluded"].split(":", 1)[0]
            excluded[kind] = excluded.get(kind, 0) + 1
        else:
            kept.append((verdict["score"], job))
    # Score first, then the most recent offer: the stock already arrives sorted
    # by decreasing `first_seen`, and `sorted` is stable.
    kept = sorted(kept, key=lambda pair: -pair[0])
    return {
        "stock": len(jobs),
        "kept": len(kept),
        "digest": sum(1 for score, _ in kept if score >= digest_threshold),
        "alert": sum(1 for score, _ in kept if score >= alert_threshold),
        "excluded": dict(sorted(excluded.items(), key=lambda kv: -kv[1])),
        "top": [{"id": job.id, "title": job.title, "company": job.company,
                 "location": job.location, "score": score}
                for score, job in kept[:top]],
    }


def rescore_user(db, user_id: int, finance) -> int:
    """Stage 2 on this user's whole open stock. Zero model calls."""
    sp = load_scoring_prefs(db, user_id)
    return score_jobs(db, user_id, sp, finance,
                      db.get_open_retained_jobs(visible_to=user_id), new=False)


def on_preferences_saved(db, user_id: int, *, finance) -> int:
    """What saving the form triggers, when the flag is true.

    Plugged into batch 3's `app[PREFERENCES_SAVED]` by `main`. The owner also
    gets their mirror refreshed, otherwise the next day's digest would still
    follow their old criteria.
    """
    written = rescore_user(db, user_id, finance)
    if user_id == OWNER_USER_ID:
        UserScores(db).mirror_to_jobs(OWNER_USER_ID)
    # The gate's refusals are NOT forgotten here: the next cycle does it
    # (`reopen_gate_if_wishes_changed`), before it reads the preferences.
    # Forgotten from this thread, a cycle already running on the old snapshot
    # would refuse them again and freeze them under the old criteria.
    return written


def ensure_scored(db, user_id: int, finance) -> int:
    """Stage 2 on the stock for an account that has no row yet.

    An account invited after the switch only had rows for the offers
    collected since, and none at all until its first save: its board was
    empty. Free and local; 0 when the account already has rows.
    """
    with db._conn() as conn:
        has_rows = conn.execute(
            "SELECT 1 FROM user_job_scores WHERE user_id = ? LIMIT 1",
            (user_id,)).fetchone()
    if has_rows:
        return 0
    return rescore_user(db, user_id, finance)


# A cycle refines at least this many offers when its pre-scores allow, taking
# them down to `REFINE_MARGIN` points under the threshold (see `refine`).
REFINE_FLOOR = 5
REFINE_MARGIN = 10

# Feedback examples passed to the refining prompt, like the old path.
_FEEDBACK_EXAMPLES = 10


async def refine(jobs, user, sp, llm, db) -> int:
    """Stage 3: refines the offers that deserve it, as long as the budget
    holds.

    Candidates: those of `jobs` with a row for this user, neither excluded nor
    already refined, with a pre-score >= `refine_threshold`. By decreasing
    pre-score: if the budget stops on the way, the best ones will have been
    refined.

    The budget is checked BEFORE each call (`budget.can_spend`: the month's cap
    with top-ups, exemption, global cap): the last call can therefore exceed it
    by one call, a few tenths of a cent, rather than estimating in advance a
    cost only the response knows.

    Each call is charged to the user, even if it returned nothing: it was paid
    for. Returns the number of offers refined.
    """
    from src.thresholds import effective   # thresholds -> user_prefs only
    scores = UserScores(db)
    rows = scores.rows(user.id)
    threshold = effective(db, user.id, sp).refine
    open_rows = [
        (rows[job.id], job) for job in jobs
        if job.id in rows
        and rows[job.id]["excluded"] is None
        and rows[job.id]["refined_at"] is None
    ]
    open_rows.sort(key=lambda pair: (-(pair[0]["prescore"] or 0), pair[1].id))
    candidates = [pair for pair in open_rows
                  if (pair[0]["prescore"] or 0) >= threshold]
    # A thin cycle tops up with the best pre-scores just under the threshold.
    # The pre-score is a rough guess (no model): a Barcelona automation profile
    # had Bitpanda, EY and SiteMinder stuck at 51 under a 55 threshold, never
    # looked at (users audit, 2026-11-30).
    if len(candidates) < REFINE_FLOOR:
        near = [pair for pair in open_rows
                if threshold - REFINE_MARGIN <= (pair[0]["prescore"] or 0) < threshold]
        candidates += near[:REFINE_FLOOR - len(candidates)]
    if not candidates:
        return 0

    liked, disliked = db.get_feedback_examples(
        limit=_FEEDBACK_EXAMPLES, with_context=True, user_id=user.id)

    done = 0
    for row, job in candidates:
        if not budget.can_spend(db, user):
            logger.info("refining stopped: budget reached for user %s "
                        "(%d offer(s) keep their pre-score)",
                        user.id, len(candidates) - done)
            break
        try:
            result, usage = await llm.refine_job(
                job, profile_text=refine_profile(sp), liked=liked,
                disliked=disliked, language=user_language(user))
        except Exception:
            logger.exception("refining failed for %s (user %s)",
                             job.id, user.id)
            continue
        llm_usage.record(db, user_id=user.id, purpose="refine",
                         input_tokens=usage.input_tokens,
                         output_tokens=usage.output_tokens,
                         cost_eur=usage.cost_eur)
        if result is None:
            continue
        score, axes = compose_refined(job, sp, row["axes"] or {}, result)
        scores.upsert(user.id, job.id, excluded=None, prescore=row["prescore"],
                      score=score, axes=axes, refined_at=_now())
        done += 1
    return done


async def score_cycle(db, users, new_jobs, llm, finance) -> None:
    """Stages 2 and 3 on the cycle's new offers, for each user.

    A user whose criteria or refining fail is logged and skipped: the others
    are rated anyway. Sequential, like the rest of the cycle: one model call at
    a time.

    Only the served accounts (`user_prefs.served`): one that never saved its
    preferences gets no score until it does.
    """
    if not new_jobs:
        return
    for user in user_prefs.served(db, users):
        try:
            sp = load_scoring_prefs(db, user.id)
            score_jobs(db, user.id, sp, finance, new_jobs, new=True)
            refined = await refine(new_jobs, user, sp, llm, db)
            logger.info("personal scoring: user %s, %d offer(s), "
                        "%d refined", user.id, len(new_jobs), refined)
        except Exception:
            logger.exception("personal scoring failed for user %s",
                             user.id)
