import logging
import re

from src import preferences
from src.calibration import apply_bias, bias_for
from src.config import CityCost, FinanceConfig
from src.geo import city_key
from src.llm import ScoreResult
from src.models import Job
from src.salary import daily_rate_to_annual, plausible_annual
from src.workmode import detect_work_mode

logger = logging.getLogger(__name__)

# Beyond this monthly delta, the money axis saturates at 100 (or 0). 2000
# rather than 1000: measured on the cities of config.yml, a scale at 1000
# saturated from Berlin on (+1129 €/month) and no longer told the top of the
# range apart, precisely where the trade-off happens.
_MONEY_SCALE_EUR = 2000

CONTRACT_FREELANCE = "contractor"


def to_eur(amount: float, currency: str | None, finance: FinanceConfig) -> float | None:
    """Convert to euros, or refuse.

    An unknown currency returns None rather than a guess: treating 50000 SEK
    as 50000 EUR would invent a fivefold pay rise out of nothing.
    """
    code = (currency or "EUR").upper()
    rate = finance.currency_to_eur.get(code)
    return None if rate is None else amount * rate


def _midpoint(low, high) -> float | None:
    """The middle of a range one bound of which may be missing."""
    if low is None and high is None:
        return None
    if low is None:
        return float(high)
    if high is None:
        return float(low)
    return (float(low) + float(high)) / 2


def is_mission(job: Job) -> bool:
    """True for a mission billed per day rather than a salaried job.

    The contract declared by the source is authoritative; failing that, a day
    rate present and no annual salary unambiguously designate a mission.
    """
    if job.contract == CONTRACT_FREELANCE:
        return True
    return bool((job.tjm_min or job.tjm_max) and not job.salary_min)


def cost_city(job: Job, finance: FinanceConfig) -> CityCost | None:
    """Costs of the future place; the current situation stays a separate
    reference."""
    if detect_work_mode(job) == "remote":
        return finance.cities.get(finance.remote_residence_city)
    key = city_key(job.location)
    return finance.cities.get(key) if key else None


def annual_gross_eur(job: Job, finance: FinanceConfig) -> tuple[float | None, float]:
    """(gross annual in euros, applicable deduction rate).

    Two markets, two ways of counting. A mission is billed per day: its
    turnover is only comparable to a salary once contributions, tax and
    overheads are removed. Without this conversion, the day rate was collected
    by Free-Work and Welcome to the Jungle, stored in the database — and never
    read: a mission at 700 €/day and one at 300 € got exactly the same score.
    """
    if is_mission(job):
        tjm = _midpoint(job.tjm_min, job.tjm_max)
        figure = daily_rate_to_annual(
            None if tjm is None else round(tjm), finance.freelance_billable_days
        )
        if plausible_annual(figure) is None:
            return None, finance.freelance_charge_rate
        return to_eur(figure, job.currency, finance), finance.freelance_charge_rate

    gross_annual = plausible_annual(_midpoint(job.salary_min, job.salary_max))
    if gross_annual is None:
        return None, 0.0
    city = cost_city(job, finance)
    return to_eur(gross_annual, job.currency, finance), (city.tax_rate if city else 0.0)


def estimate_net_delta(job: Job, finance: FinanceConfig) -> int | None:
    """Monthly disposable income versus the candidate's current situation.

    Returns euros per month. None when the salary or the city is unknown —
    an unknown is not a zero, and must not be scored as neutral-by-accident.
    """
    city = cost_city(job, finance)
    if city is None:
        return None

    baseline = finance.cities.get(finance.baseline_city)
    if baseline is None:
        # Empty: an account that has not chosen its city yet (the form requires
        # it on saving, not the preview). Nothing to report, an error per offer
        # would drown the log.
        if finance.baseline_city:
            logger.error("baseline city %s missing from finance config",
                         finance.baseline_city)
        return None
    # No current pay declared: there is nothing to compare with. Counting it
    # as 0 € made every salary a large gain — money pinned at 100 for any
    # account that left the field empty (2026-11-30 users audit).
    if finance.current_net_monthly <= 0:
        return None

    gross, tax_rate = annual_gross_eur(job, finance)
    if gross is None:
        return None
    # A salaried job is taxed where it is lived; a mission carries its own rate
    # of contributions, which does not depend on the city.
    if not is_mission(job):
        tax_rate = city.tax_rate

    net_monthly = gross * (1 - tax_rate) / 12
    disposable = net_monthly - city.rent - city.living

    baseline_disposable = (
        finance.current_net_monthly - baseline.rent - baseline.living
    )

    return round(disposable - baseline_disposable)


def money_score(net_delta: int | None) -> int | None:
    """Map a monthly delta onto 0-100, with 50 meaning 'same as today'.

    Returns None when the delta is unknown, which is the common case: almost
    no ATS publishes a salary. Scoring that as a flat 50 would turn a fifth of
    every score into a constant that separates nothing.
    """
    if net_delta is None:
        return None
    scaled = 50 + (net_delta / _MONEY_SCALE_EUR) * 50
    return max(0, min(100, round(scaled)))


def housing_score(difficulty: int | None) -> int | None:
    """Turn a 1-5 housing difficulty into a 0-100 score.

    Separate from rent, which is already counted in the disposable income:
    this axis measures how punishing the hunt itself is — scarcity, opaque
    agencies, scams, decisions demanded within hours.
    """
    if difficulty is None:
        return None
    return max(0, min(100, round((5 - difficulty) * 25)))


def housing_difficulty_for(job: Job, finance: FinanceConfig) -> tuple[int | None, str]:
    """(difficulty, note) of the move this offer implies — if there is one.

    Remote work can also imply a move. Without a chosen future residence, the
    difficulty stays unknown. In the current city, this axis does not apply.
    Without a current city, whether the offer implies a move at all is
    unknown: a Parisian would be charged Paris's housing hunt.
    """
    if not finance.baseline_city:
        return None, ""
    key = (finance.remote_residence_city if detect_work_mode(job) == "remote"
           else city_key(job.location))
    if key is None or key == finance.baseline_city:
        return None, ""
    city = finance.cities.get(key)
    if city is None:
        return None, ""
    return city.housing_difficulty, city.housing_note


def weighted_score(
    result: ScoreResult,
    money: int | None,
    weights: dict[str, int],
    housing: int | None = None,
) -> int:
    """Weighted average over the axes we actually know.

    When the money axis is unknown its weight is dropped and the remaining
    weights are renormalised, so a job with no published salary is judged on
    the same scale as one that has it.
    """
    axes = {
        "growth": result.growth,
        "passion": result.passion,
        "stack": result.stack,
    }
    if money is not None:
        axes["money"] = money
    if housing is not None:
        axes["housing"] = housing

    applicable = {k: w for k, w in weights.items() if k in axes}
    total = sum(axes[k] * w for k, w in applicable.items())
    return max(0, min(100, round(total / sum(applicable.values()))))


def tier_points(job: Job, tier_bonus: dict[str, int] | None) -> int:
    """Employer rating points, zero on a mission.

    On a freelance mission one does not put the intermediary on one's CV, one
    puts the mission: the rating of the employer publishing the ad buys nothing
    there.
    """
    if is_mission(job):
        return 0
    return (tier_bonus or {}).get((job.tier or "C").upper(), 0)


# Beyond senior, a title is a stretch whatever the text: "staff" is a bit bold;
# "senior" is fine.
_ABOVE_SENIOR = re.compile(
    r"\b(staff|principal|distinguished|head|lead|architect|architecte)\b",
    re.IGNORECASE,
)
_SENIOR = re.compile(
    r"\b(senior|sr|confirm[ée]e?|exp[ée]riment[ée]e?)\b", re.IGNORECASE
)


def effective_seniority(title: str, model_fit: str | None,
                        years_experience: int = 0) -> str:
    """The seniority verdict, corrected by the title when it is clear-cut.

    The prompt judged the gap on "three years of experience" while the profile
    has four: 473 kept offers out of 1095 were judged too ambitious, down to a
    mere "Senior Data Platform Engineer" at Deezer. The title therefore settles
    the two clear-cut cases — and does so on the already rated stock, with no
    new model call.
    """
    fit = model_fit or "match"
    if _ABOVE_SENIOR.search(title or ""):
        return "under"
    senior_title = bool(_SENIOR.search(title or ""))
    # "Senior" is fine for the owner's four years, not for a junior: below
    # `preferences.JUNIOR_YEARS` declared years, the word itself means "above my level".
    # 0 is the form's silence, read as no information.
    if senior_title and 0 < years_experience < preferences.JUNIOR_YEARS:
        return "under"
    if fit == "under" and senior_title:
        return "match"
    return fit


def mission_penalty(job: Job, terms: dict[str, int] | None) -> int:
    """Points removed from a mission below its rate and duration floors.

    The prompt asks the model to judge the rate and the duration outside its
    score, and nothing counted them elsewhere: measured on 2026-09-15, 46
    missions out of 167 lasted less than eight months, including a one-month
    one rated 66, and a mission with no published rate led the ranking and
    triggered an alert. Zero on a salaried job.
    """
    if not terms or not is_mission(job):
        return 0
    points = 0
    # The middle of the range, as for money: "350 to 420" does not hold a 400
    # floor on the pretext that its upper bound exceeds it.
    tjm = _midpoint(job.tjm_min, job.tjm_max)
    if tjm is None:
        points += terms.get("unknown_tjm_penalty", 0)
    elif tjm < terms.get("min_tjm", 0):
        points += terms.get("low_tjm_penalty", 0)
    if (job.duration_months is not None
            and job.duration_months < terms.get("min_months", 0)):
        points += terms.get("short_penalty", 0)
    return points


def work_mode_points(job: Job, penalty: dict[str, int] | None) -> int:
    """Points removed by work mode; unknown costs nothing."""
    mode = detect_work_mode(job)
    return (penalty or {}).get(mode, 0) if mode else 0


def presence_points(job: Job, work_mode_penalty: dict[str, int] | None,
                    onsite_days_penalty: dict[int, int] | None) -> int:
    """The on-site penalty: the days when known, the mode otherwise.

    Both measure the same thing with different precision, and adding them would
    make an offer declaring both pay twice. Days come first: they are what the
    preference names ("two days on site at most"), and ads give their number
    more often than the source declares a mode — 833 of the 1,728 open offers
    on 2026-09-20 had an unknown `work_mode`.
    """
    if job.onsite_days_per_week is not None:
        return (onsite_days_penalty or {}).get(job.onsite_days_per_week, 0)
    return work_mode_points(job, work_mode_penalty)


def _assemble(job: Job, result: ScoreResult, money: int | None,
              housing: int | None, weights: dict[str, int],
              seniority_penalty: dict[str, int] | None,
              tier_bonus: dict[str, int] | None,
              mission_terms: dict[str, int] | None = None,
              work_mode_penalty: dict[str, int] | None = None,
              prefs=None) -> int:
    """Final total: weighted average, minus the gaps to the criteria, plus the
    bonuses.

    `prefs` carries the scales for region (or zones), title, Paris ladder, job
    family, years required, level and days on site, the liked companies, as
    well as the western France ceiling. Missing, none of these rules applies:
    that is what lets the calls that do not know them keep exactly their
    result.
    """
    return assemble_lines(job, result, money, housing, weights,
                          seniority_penalty, tier_bonus, mission_terms,
                          work_mode_penalty, prefs)[0]


def assemble_lines(job: Job, result: ScoreResult, money: int | None,
                   housing: int | None, weights: dict[str, int],
                   seniority_penalty: dict[str, int] | None,
                   tier_bonus: dict[str, int] | None,
                   mission_terms: dict[str, int] | None = None,
                   work_mode_penalty: dict[str, int] | None = None,
                   prefs=None) -> tuple[int, list[tuple[str, int]]]:
    """`_assemble`'s total, and the receipt that leads to it.

    One function for both, so that "Why this score?" can never tell another
    story than the score itself. The receipt is a list of (key, points):
    `base` first (the weighted average of the axes), then each non-zero
    bonus (positive) or penalty (negative), then `clamp` when the total was
    brought back into [0, 100] and `ceiling` when the western France ceiling
    replaced it. The points always add up to the total.
    """
    base = weighted_score(result, money, weights, housing)
    years_experience = getattr(prefs, "years_experience", 0) if prefs else 0
    fit = effective_seniority(job.title, result.seniority_fit, years_experience)
    mission = is_mission(job)
    lines: list[tuple[str, int]] = [("base", base)]

    def penalty(key: str, points: int) -> None:
        if points:
            lines.append((key, -points))

    def bonus(key: str, points: int) -> None:
        if points:
            lines.append((key, points))

    penalty("seniority", (seniority_penalty or {}).get(fit, 0))
    penalty("mission_terms", mission_penalty(job, mission_terms))
    penalty("work_mode", presence_points(
        job, work_mode_penalty,
        getattr(prefs, "onsite_days_penalty", None) if prefs else None,
    ))
    bonus("tier", tier_points(job, tier_bonus))
    bonus("mission_bonus", preferences.mission_bonus_points(
        job, mission_terms, is_mission=mission
    ))

    region = None
    if prefs is not None:
        zones = getattr(prefs, "zones", None)
        if zones is not None:
            # The expectations path: the location is read from the gazetteer,
            # for the zones as for Paris and western France.
            region = preferences.place_region(job)
            bonus("zone", preferences.zone_points(
                job, zones, getattr(prefs, "remote_bonus", 0)))
        else:
            bonus("region", preferences.region_points(job, prefs.region_bonus))
            bonus("city", preferences.city_points(job, prefs.city_bonus))
        bonus("liked_company", preferences.liked_points(
            job, getattr(prefs, "companies_liked", None)))
        penalty("title", preferences.title_points(job, prefs.title_penalty))
        penalty("paris_ladder", preferences.paris_ladder_points(
            job, prefs.paris_tier_ladder, is_mission=mission, region=region
        ))
        penalty("role", preferences.role_points(job, prefs.role_penalty))
        penalty("years", preferences.years_points(
            job, prefs.years_required_penalty, years_experience))
        penalty("level", preferences.level_points(
            job, getattr(prefs, "levels", None),
            getattr(prefs, "level_penalty", 0)))

    raw = sum(points for _, points in lines)
    total = max(0, min(100, raw))
    if total != raw:
        lines.append(("clamp", total - raw))

    # The western France ceiling overrides the total, at the very end and after
    # clamping: "a permanent job or a mission in western France at a tier A or
    # S employer, on a job that is really mine, is 100". It is not a bonus, and
    # it adds to nothing.
    if prefs is not None:
        ceiling = preferences.grand_ouest_ceiling(
            job, prefs.grand_ouest_ceiling, region=region)
        if ceiling is not None:
            if ceiling != total:
                lines.append(("ceiling", ceiling - total))
            return ceiling, lines

    return total, lines


def rescore(job: Job, finance: FinanceConfig, weights: dict[str, int],
            seniority_penalty: dict[str, int] | None = None,
            tier_bonus: dict[str, int] | None = None,
            mission_terms: dict[str, int] | None = None,
            work_mode_penalty: dict[str, int] | None = None,
            prefs=None) -> int | None:
    """Recompute a stored job's total from the axes already on it.

    Touches nothing the model produced — the three axes, the summary, the
    salary estimate all stay as they were. Only what a change of weights or
    of the cost table can legitimately move is recomputed, so a tuning change
    can be measured against the whole corpus for the price of a SQL scan.

    Returns the new score, or None when the job carries no LLM axes.
    """
    if (job.score_growth is None or job.score_stack is None
            or job.score_passion is None):
        return None

    result = ScoreResult(
        growth=job.score_growth,
        passion=job.score_passion,
        stack=job.score_stack,
        summary=job.summary or "",
        language_required=job.language_required or "en",
        seniority_fit=job.seniority_fit or "match",
    )

    job.net_delta_eur = estimate_net_delta(job, finance)
    money = money_score(job.net_delta_eur)

    job.housing_difficulty, job.housing_note = housing_difficulty_for(job, finance)
    housing = housing_score(job.housing_difficulty)

    job.score_money = money
    job.score_housing = housing
    job.score = _assemble(job, result, money, housing, weights,
                          seniority_penalty, tier_bonus,
                          mission_terms, work_mode_penalty, prefs)
    return job.score


def apply_salary_estimate(job: Job, low: int | None, high: int | None,
                          confidence: str | None,
                          salary_bias: dict[str, float] | None) -> None:
    """The model's estimate, kept raw and applied when there is no salary.

    Extracted from `apply_score` so that the neutral annotation (stage 1)
    shares it word for word: two copies of this rule would drift, and an
    estimated salary would no longer mean the same thing depending on the path.
    """
    # The raw estimate is always kept, even when the ad publishes a salary: it
    # is the raw material of the bias measurement bench.
    job.salary_estimate_min = low
    job.salary_estimate_max = high

    # The advertised salary always wins; the estimate only serves when there is
    # none, corrected by the measured bias, and stays marked as such until the
    # alert. A mission keeps its day rate: plastering an annual salary estimate
    # on it would count money twice, and badly.
    if job.salary_min is None and low is not None and not is_mission(job):
        # Only a correction measured on the same market is applied.
        factor = bias_for(job.country, salary_bias or {})
        job.salary_min = apply_bias(low, factor)
        job.salary_max = apply_bias(high or low, factor)
        job.currency = "EUR"
        job.salary_is_estimated = True
        job.salary_confidence = confidence


def apply_score(job: Job, result: ScoreResult, finance: FinanceConfig,
                weights: dict[str, int],
                salary_bias: dict[str, float] | None = None,
                seniority_penalty: dict[str, int] | None = None,
                tier_bonus: dict[str, int] | None = None,
                mission_terms: dict[str, int] | None = None,
                work_mode_penalty: dict[str, int] | None = None,
                prefs=None) -> None:
    """Write every score-derived field onto the job, in place."""
    apply_salary_estimate(job, result.salary_min_eur, result.salary_max_eur,
                          result.salary_confidence, salary_bias)

    job.net_delta_eur = estimate_net_delta(job, finance)
    money = money_score(job.net_delta_eur)  # None when the salary is unknown

    job.housing_difficulty, job.housing_note = housing_difficulty_for(job, finance)
    housing = housing_score(job.housing_difficulty)

    job.score_growth = result.growth
    job.score_passion = result.passion
    job.score_stack = result.stack
    job.score_money = money
    job.score_housing = housing
    job.summary = result.summary
    job.risks = result.risks
    job.summary_en = getattr(result, "summary_en", "") or None
    job.risks_en = list(getattr(result, "risks_en", []) or [])
    job.language_required = result.language_required
    job.seniority_fit = result.seniority_fit
    job.missing_skills = result.missing_skills

    # Copied onto the offer, and not only kept in the model's result:
    # `Database.save` reads the Job. A field that stayed in `ScoreResult` would
    # never reach the database.
    job.role_family = result.role_family
    job.years_required = result.years_required
    job.onsite_days_per_week = result.onsite_days_per_week

    # The seniority gap removes points from the assembled score rather than
    # forming an axis: it is a category, not a continuous rating. The
    # employer's rating adds some, for the same reason.
    job.score = _assemble(job, result, money, housing, weights,
                          seniority_penalty, tier_bonus,
                          mission_terms, work_mode_penalty, prefs)
