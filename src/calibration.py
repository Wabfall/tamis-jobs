"""Measure how far the model's salary estimates sit from reality.

European employers almost never publish a salary, so there is no local ground
truth to learn from. Postings that do publish one — today overwhelmingly US
listings — are still usable as a calibration harness: the model estimates
blind, and the gap to the published figure measures its optimism. The market
differs, so the factor transfers imperfectly; it is a correction, not a truth.
"""

import logging
import statistics

logger = logging.getLogger(__name__)

# Below this, a factor would be noise presented as a measurement.
MIN_SAMPLES = 20

# Beyond this, it is no longer an estimation bias but a data problem (currency
# misread, day rate taken for an annual one).
_MAX_PLAUSIBLE_FACTOR = 3.0
_MIN_PLAUSIBLE_FACTOR = 1 / _MAX_PLAUSIBLE_FACTOR


def measure_bias(pairs: list[tuple[float | None, float | None]]) -> float | None:
    """Median ratio estimate/published over usable pairs, or None.

    The median rather than the mean: a single mis-parsed figure would drag an
    average anywhere, and mis-parsed figures are exactly what we have seen.
    """
    ratios = [
        estimate / published
        for estimate, published in pairs
        if estimate and published and published > 0
    ]
    if len(ratios) < MIN_SAMPLES:
        return None

    factor = statistics.median(ratios)
    if not _MIN_PLAUSIBLE_FACTOR <= factor <= _MAX_PLAUSIBLE_FACTOR:
        logger.warning(
            "implausible calibration factor (%.2f over %d points), ignored",
            factor, len(ratios),
        )
        return None
    return factor


def apply_bias(amount: int | None, factor: float | None) -> int | None:
    """Bring an estimate back towards observed reality."""
    if amount is None or not factor:
        return amount
    return round(amount / factor)


async def run_calibration_pass(db, llm, limit: int = 25) -> int:
    """Ask the model to estimate postings whose real salary we already know.

    Runs outside the collection cycle on purpose: the postings that publish a
    salary are almost all outside the search perimeter, so they never reach
    the scorer. Estimating them costs a few cents and is the only way to
    measure the model against ground truth.
    """
    awaiting = db.get_jobs_awaiting_estimate(limit)
    measured = 0

    for job in awaiting:
        try:
            result = await llm.score_job(job, liked=[], disliked=[])
        except Exception:
            logger.exception("calibration estimate impossible for %s", job.id)
            continue
        if result is None or result.salary_min_eur is None:
            continue
        db.set_salary_estimate(job.id, result.salary_min_eur, result.salary_max_eur)
        measured += 1

    if measured:
        logger.info("calibration: %d estimate(s) recorded", measured)
    return measured


# The market expected for a given country. Salaries only compare within a
# market: a correction measured in the United States, where tech pay is
# structurally much higher, would degrade a European estimate instead of
# improving it.
_COUNTRY_CURRENCY = {
    "GB": "GBP", "US": "USD", "CA": "CAD", "CH": "CHF",
    "SE": "SEK", "DK": "DKK", "NO": "NOK", "PL": "PLN", "CZ": "CZK",
}


def expected_currency(country: str | None) -> str:
    """Currency a salary would plausibly be quoted in for this country."""
    return _COUNTRY_CURRENCY.get((country or "").upper(), "EUR")


def measure_bias_by_market(
    observations: list[tuple[float | None, float | None, str | None]],
) -> dict[str, float]:
    """One factor per market, each needing its own evidence.

    A single pooled factor would be dominated by whichever market publishes
    salaries most — today the United States, which is precisely the market
    the search does not target.
    """
    grouped: dict[str, list[tuple[float | None, float | None]]] = {}
    for estimate, published, currency in observations:
        grouped.setdefault((currency or "EUR").upper(), []).append((estimate, published))

    factors = {}
    for market, pairs in grouped.items():
        factor = measure_bias(pairs)
        if factor is not None:
            factors[market] = factor
    return factors


def bias_for(country: str | None, factors: dict[str, float]) -> float | None:
    """Correction factor applicable to a job in this country, if any."""
    return factors.get(expected_currency(country))
