"""The measurement bench of the switch to three-stage scoring.

The spec sets the criterion: the new path's Spearman(score, rating), on the
owner's ratings, must be at least equal to the old one's, and no offer from a
rejected family may exceed the alert threshold. This module computes both and
says whether the switch is possible; it switches nothing.

Spearman in pure Python (Pearson on average ranks): scipy is not a dependency
of the repository, and 88 points do not justify it.
"""
import copy
import dataclasses
import math
import os
import tempfile
from dataclasses import dataclass, field

from src import user_prefs
from src.calibration import measure_bias_by_market
from src.database import Database
from src.llm import Annotation, Refinement
from src.personal_scoring import (apply_annotation, compose_refined,
                                  hard_filter, pre_llm_reason, prescore,
                                  refine_profile)
from src.scorer import rescore, to_eur


def _ranks(values: list[float]) -> list[float]:
    """Ranks from 1, ties getting the average of their ranks."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start
        while end + 1 < len(order) and values[order[end + 1]] == values[order[start]]:
            end += 1
        average = (start + end) / 2 + 1
        for position in range(start, end + 1):
            ranks[order[position]] = average
        start = end + 1
    return ranks


def spearman(xs: list[float], ys: list[float]) -> float | None:
    """Rank correlation, or None when it makes no sense.

    None under three points or for a constant series: a coefficient computed on
    that would be noise presented as a measurement.
    """
    if len(xs) != len(ys) or len(xs) < 3:
        return None
    rx, ry = _ranks(list(xs)), _ranks(list(ys))
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    vx = sum((a - mx) ** 2 for a in rx)
    vy = sum((b - my) ** 2 for b in ry)
    if vx == 0 or vy == 0:
        return None
    return cov / math.sqrt(vx * vy)


def rejected_families(sp) -> set[str]:
    """The families the owner refuses: a positive penalty, or excluded."""
    penalised = {family for family, points
                 in (sp.preferences.role_penalty or {}).items() if points > 0}
    return penalised | set(sp.excluded_role_families)


@dataclass
class FidelityReport:
    rated: int
    rho_old: float | None
    rho_new: float | None
    old_threshold: int
    new_threshold: int
    rejected_old: list[str] = field(default_factory=list)
    rejected_new: list[str] = field(default_factory=list)
    # Offers annotation could not read: out of the measurement, and counted.
    failures: int = 0

    @property
    def passes(self) -> bool:
        """The spec's criterion, word for word."""
        return (self.rho_old is not None and self.rho_new is not None
                and self.rho_new >= self.rho_old and not self.rejected_new)


def build_report(ratings: dict[str, int], old_scores: dict[str, int | None],
                 new_scores: dict[str, int | None],
                 old_families: dict[str, str | None],
                 new_families: dict[str, str | None], *, rejected: set[str],
                 old_threshold: int, new_threshold: int,
                 failures: int = 0) -> FidelityReport:
    """The report, from both paths' scores.

    `new_scores[j]` is None when the hard filter excludes the offer: it counts
    as 0 in the correlation, because the user no longer sees it. An offer
    missing from `new_scores` (failed annotation) leaves the measurement for
    both paths, which stay compared on the same sample.
    """
    notes = [j for j in ratings
             if j in new_scores and old_scores.get(j) is not None]
    labels = [ratings[j] for j in notes]
    rho_old = spearman([old_scores[j] for j in notes], labels)
    rho_new = spearman([new_scores[j] or 0 for j in notes], labels)

    def above(scores, families, threshold):
        return sorted(j for j, s in scores.items()
                      if s is not None and s >= threshold
                      and (families.get(j) or "") in rejected)

    return FidelityReport(
        rated=len(notes), rho_old=rho_old, rho_new=rho_new,
        old_threshold=old_threshold, new_threshold=new_threshold,
        rejected_old=above(old_scores, old_families, old_threshold),
        rejected_new=above(new_scores, new_families, new_threshold),
        failures=failures,
    )


def _rho(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+.3f}"


def format_report(report: FidelityReport) -> str:
    lines = [
        f"Ratings measured: {report.rated}"
        + (f" ({report.failures} offer(s) not annotated, out of the measurement)"
           if report.failures else ""),
        f"Spearman(score, rating): old {_rho(report.rho_old)} · "
        f"new {_rho(report.rho_new)}",
        f"Rejected families above the alert threshold: old "
        f"{len(report.rejected_old)} (>= {report.old_threshold}) · new "
        f"{len(report.rejected_new)} (>= {report.new_threshold})",
    ]
    if report.rejected_new:
        lines.append("  offers involved: " + ", ".join(report.rejected_new[:10]))
    lines.append("SWITCH POSSIBLE" if report.passes else
                 "SWITCH REFUSED: keep multi_user_scoring false")
    return "\n".join(lines)


def load_export(db: Database, rows: list[dict]) -> None:
    """Reloads the exported offers into a throwaway local database.

    Only the columns the local schema knows are inserted: the export may come
    from a database that has others (a batch deployed later).
    """
    with db._conn() as conn:
        columns = [r[1] for r in conn.execute("PRAGMA table_info(jobs)")]
        for row in rows:
            present = [c for c in columns if c in row]
            conn.execute(
                f"INSERT OR REPLACE INTO jobs ({','.join(present)}) "
                f"VALUES ({','.join('?' * len(present))})",
                [row[c] for c in present],
            )


def old_path_score(job, search, finance) -> int | None:
    """The old path: `rescore` with config.yml, on the old prompt's axes.

    Replayed rather than read: today's config is what is compared, not that of
    the day the offer was rated. On a copy, `rescore` writes.
    """
    fresh = rescore(copy.copy(job), finance, search.weights,
                    search.seniority_penalty, search.tier_bonus,
                    search.mission_terms, search.work_mode_penalty,
                    prefs=search.preferences)
    return fresh if fresh is not None else job.score


async def new_path_score(job, sp, finance, llm, cache: dict, *,
                         salary_bias=None, esn_names=(), refine: bool = True):
    """The new path on one offer: (score, family), or None if annotation fails.

    The score is None when the pre-LLM gate refuses the offer (it would never
    be annotated: no call here either) or when the hard filter excludes it
    after annotation. Refining gets EMPTY feedback: passing it would make the
    model read the very ratings it is measured against. `cache` keeps
    annotation and refining per offer, so that a second measurement costs
    nothing.
    """
    if pre_llm_reason(job, sp) is not None:
        return None, job.role_family
    entry = cache.setdefault(job.id, {})
    if "annotation" not in entry:
        annotation, _ = await llm.annotate_job(job)
        if annotation is None:
            return None
        entry["annotation"] = dataclasses.asdict(annotation)
    scored = copy.copy(job)
    apply_annotation(scored, Annotation(**entry["annotation"]), finance,
                     salary_bias, esn_names)
    family = scored.role_family
    if hard_filter(scored, sp) is not None:
        return None, family
    pre, axes = prescore(scored, sp, finance)
    if not refine or pre < sp.refine_threshold:
        return pre, family
    if "refinement" not in entry:
        result, _ = await llm.refine_job(scored, profile_text=refine_profile(sp),
                                         liked=[], disliked=[])
        entry["refinement"] = None if result is None else dataclasses.asdict(result)
    if entry["refinement"] is None:
        return pre, family
    score, _ = compose_refined(scored, sp, axes,
                               Refinement(**entry["refinement"]))
    return score, family


async def measure(export: dict, config, llm, *, profile_text: str, cache: dict,
                  refine: bool = True, scope: str = "stock") -> FidelityReport:
    """Replays both paths on the export and returns the report.

    `scope="stock"` annotates the whole open stock on top of the rated offers,
    to count the rejected families above the threshold where they strike: the
    digest and the alerts. `scope="notes"` limits itself to rated offers, for a
    first reading at a few cents.

    The owner's criteria are the export's if it carries them (batch 3
    deployed), otherwise the prefill from config.yml and the profile.
    """
    ratings = {r["job_id"]: int(r["rating"]) for r in export["ratings"]}
    if export.get("owner_preferences"):
        sp = user_prefs.to_scoring(user_prefs.validate(export["owner_preferences"]))
    else:
        sp = user_prefs.to_scoring(user_prefs.from_config(config, profile_text))

    # A throwaway database. `ignore_cleanup_errors`: under Windows, sqlite3
    # keeps the file open until garbage collection.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db = Database(os.path.join(tmp, "fidelite.db"),
                      listing_max_days=config.search.listing_max_days)
        load_export(db, export["jobs"])
        salary_bias = measure_bias_by_market([
            (estimation, to_eur(published, currency, config.finance), currency)
            for estimation, published, currency in db.get_salary_observations()
        ])
        universe = {}
        if scope == "stock":
            universe.update({j.id: j for j in db.get_open_retained_jobs()})
        for job_id in ratings:
            job = db.get_by_id(job_id)
            if job is not None:
                universe[job_id] = job

    old, old_families, new, new_families = {}, {}, {}, {}
    failures = 0
    for job_id, job in universe.items():
        old[job_id] = old_path_score(job, config.search, config.finance)
        old_families[job_id] = job.role_family
        result = await new_path_score(
            job, sp, config.finance, llm, cache, salary_bias=salary_bias,
            esn_names=getattr(config.search, "esn", []), refine=refine)
        if result is None:
            failures += 1
            continue
        new[job_id], new_families[job_id] = result

    return build_report(ratings, old, new, old_families, new_families,
                        rejected=rejected_families(sp),
                        old_threshold=config.search.alert_threshold,
                        new_threshold=sp.alert_threshold, failures=failures)


# --- the fidelity each account sees (quarter, project 4) -----------------------

# Under this many ratings, a coefficient is noise: the page says how many are
# missing instead of showing one.
MIN_RATINGS = 20
# How many disagreements the page lists.
DISAGREEMENTS = 3


def _rated(db, user_id: int) -> list:
    """(job id, personal score, rating) for each rated offer with a score."""
    with db._conn() as conn:
        rows = conn.execute(
            """SELECT f.job_id AS id, u.score AS score, f.rating AS rating
               FROM feedback f JOIN user_job_scores u
                 ON u.user_id = f.user_id AND u.job_id = f.job_id
               WHERE f.user_id = ? AND f.rating IS NOT NULL
                 AND u.score IS NOT NULL""", (user_id,)).fetchall()
    return [(r["id"], r["score"], r["rating"]) for r in rows]


def measure_user(db, user_id: int) -> tuple[int, float | None]:
    """(ratings counted, Spearman between this account's score and rating)."""
    rated = _rated(db, user_id)
    if len(rated) < MIN_RATINGS:
        return len(rated), None
    return len(rated), spearman([s for _, s, _ in rated],
                                [r for _, _, r in rated])


def record_nightly(db, users, *, day: str | None = None) -> int:
    """One `user_fidelity` row per active account. Returns rows written."""
    from datetime import datetime, timezone
    day = day or datetime.now(timezone.utc).date().isoformat()
    written = 0
    with db._conn() as conn:
        for user in users:
            if not getattr(user, "is_active", True):
                continue
            n, rho = measure_user(db, user.id)
            conn.execute(
                "INSERT OR REPLACE INTO user_fidelity (user_id, day, n, rho) "
                "VALUES (?,?,?,?)", (user.id, day, n, rho))
            written += 1
    return written


def what_if(db, user_id: int, sp, finance) -> float | None:
    """The fidelity these (unsaved) expectations would have on the same
    ratings: stage 2 recomputed with the stored annotations, no model call."""
    from src.personal_scoring import UserScores, judge
    rated = _rated(db, user_id)
    if len(rated) < MIN_RATINGS:
        return None
    existing = UserScores(db).rows(user_id)
    scores, ratings = [], []
    for job_id, _, rating in rated:
        job = db.get_by_id(job_id)
        if job is None:
            continue
        verdict = judge(job, sp, finance, existing.get(job_id))
        if verdict["score"] is None:
            continue
        scores.append(verdict["score"])
        ratings.append(rating)
    return spearman(scores, ratings)


def summary(db, user_id: int) -> dict:
    """What "My expectations" shows: now, the trend, the worst disagreements."""
    n, rho = measure_user(db, user_id)
    with db._conn() as conn:
        history = conn.execute(
            "SELECT day, n, rho FROM user_fidelity WHERE user_id = ? "
            "ORDER BY day DESC LIMIT 30", (user_id,)).fetchall()
    rated = _rated(db, user_id)
    # The farthest apart: a 1 at a high score, a 5 at a low one. The rating
    # brought to the score's scale (1 -> 0, 5 -> 100) gives the gap.
    gaps = sorted(rated, key=lambda r: -abs(r[1] - (r[2] - 1) * 25))
    worst = []
    for job_id, score, rating in gaps[:DISAGREEMENTS]:
        job = db.get_by_id(job_id)
        if job is not None:
            worst.append({"id": job_id, "title": job.title,
                          "company": job.company, "score": score,
                          "rating": rating})
    return {"n": n, "rho": None if rho is None else round(rho, 2),
            "needed": max(0, MIN_RATINGS - n),
            "history": [dict(h) for h in reversed(history)],
            "disagreements": worst}
