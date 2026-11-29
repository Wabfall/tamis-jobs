"""What an amount is worth per year, and whether it is believable.

The plausibility bounds lived in three copies — the Ashby parser, the
calibration queries, and nowhere in the scorer, which is nonetheless the only
place where a wrong amount really moves a score. A single copy keeps them from
drifting, and above all keeps a fourth caller from forgetting to protect
itself.
"""

import logging

logger = logging.getLogger(__name__)

# Plausibility bounds for an ANNUAL pay, all currencies together. A faulty
# parser has already produced seven-figure amounts, and a source returning an
# hourly rate produces two-figure ones.
MIN_ANNUAL = 15_000
MAX_ANNUAL = 600_000

# Periods met in the aggregators, and their multiplier to annual. Indeed
# publishes hourly pay in France as in the United States, and JobSpy returns it
# as is in its `interval` column.
#
# 1,607 h: the French legal annual working time (35 h over 45.7 weeks). Taken
# rather than 52x35 because it accounts for paid holidays, and an hourly rate
# annualised at 1,820 h would overestimate by 13 %.
_PERIOD_TO_ANNUAL = {
    "hourly": 1607,
    "hour": 1607,
    "daily": 218,      # jours ouvres moyens, conges deduits
    "day": 218,
    "weekly": 52,
    "week": 52,
    "monthly": 12,
    "month": 12,
    "yearly": 1,
    "year": 1,
    "annual": 1,
    "annually": 1,
}


def plausible_annual(amount: int | float | None) -> int | None:
    """The amount, if it can be an annual salary. Otherwise None.

    An unknown beats a wrong value: outside the bounds, the money axis is
    removed from the score and the other axes share its weight, which is
    exactly the right behaviour. Keeping the aberrant value buries the offer
    under a disposable income of -3,000 EUR/month whose cause nobody will see.
    """
    if amount is None:
        return None
    try:
        value = int(round(float(amount)))
    except (TypeError, ValueError):
        return None
    if not MIN_ANNUAL <= value <= MAX_ANNUAL:
        return None
    return value


def annualise(amount, period: str | None) -> int | None:
    """Brings an amount to annual from its declared period.

    A missing or unknown period returns None rather than assuming annual: that
    assumption is precisely what turns "3,800 EUR per month" into an annual
    salary of 3,800 EUR, so a money score of zero for a decent offer.
    """
    if amount is None:
        return None
    factor = _PERIOD_TO_ANNUAL.get(str(period or "").strip().lower())
    if factor is None:
        logger.debug("salary period unusable: %r", period)
        return None
    try:
        return int(round(float(amount) * factor))
    except (TypeError, ValueError):
        return None


def daily_rate_to_annual(tjm: int | None, billable_days: int) -> int | None:
    """Annual turnover of a mission billed per day."""
    if not tjm or tjm <= 0:
        return None
    return int(round(tjm * billable_days))
