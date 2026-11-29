import logging
import re
from datetime import datetime

from src.geo import infer_country, normalise_country
from src.models import Job
from src.sources.base import BaseSource, looks_remote

logger = logging.getLogger(__name__)

_CURRENCY_SYMBOLS = {"€": "EUR", "£": "GBP", "$": "USD", "kr": "SEK"}
_AMOUNT_RE = re.compile(r"([€£$])\s*([\d.,]+)\s*(k?)", re.IGNORECASE)

# A daily or hourly rate is not an annual salary: letting it through would
# bring in 845 where the model expects 84500.
_NON_ANNUAL = ("per day", "/ day", "/day", "par jour", "daily",
               "per hour", "/ hour", "/hour", "hourly", "per month", "/ month")

# Plausibility bounds for an annual pay, all currencies together. Outside this
# range, knowing nothing beats knowing wrong.
_MIN_ANNUAL = 15_000
_MAX_ANNUAL = 600_000


def _to_amount(digits: str, has_k_suffix: bool) -> int | None:
    """Read one figure, K suffix included.

    The dot changes meaning with context: in "84.5K" it is decimal, in "55.000"
    it separates thousands. The K suffix decides.
    """
    cleaned = digits.replace(",", "") if has_k_suffix else digits.replace(",", "").replace(".", "")
    try:
        value = float(cleaned)
    except ValueError:
        return None
    if has_k_suffix:
        value *= 1000
    return round(value)


def parse_compensation(summary: str | None) -> tuple[int | None, int | None, str | None]:
    """Parse an Ashby compensation summary like '€55,000 - €70,000'."""
    if not summary:
        return None, None, None

    lowered = summary.lower()
    if any(marker in lowered for marker in _NON_ANNUAL):
        return None, None, None

    matches = _AMOUNT_RE.findall(summary)
    if not matches:
        return None, None, None

    values: list[int] = []
    currency = None
    for symbol, digits, k_suffix in matches:
        currency = currency or _CURRENCY_SYMBOLS.get(symbol)
        amount = _to_amount(digits, bool(k_suffix))
        if amount is not None and _MIN_ANNUAL <= amount <= _MAX_ANNUAL:
            values.append(amount)

    if not values:
        return None, None, None
    return min(values), max(values), currency


class AshbySource(BaseSource):
    access_tier = "official"

    def __init__(self, board: str, theme: str):
        self.board = board
        self.theme = theme
        self.name = f"ashby:{board}"

    async def fetch(self) -> list[Job]:
        url = (
            f"https://api.ashbyhq.com/posting-api/job-board/{self.board}"
            "?includeCompensation=true"
        )
        try:
            payload = await self._get_json(url)
        except RuntimeError as e:
            raise RuntimeError(f"ashby board '{self.board}': {e}") from e
        return self._parse(payload)

    def _parse(self, payload: dict) -> list[Job]:
        jobs: list[Job] = []
        for entry in payload.get("jobs", []):
            location = entry.get("location") or ""
            country = _country_from_address(entry.get("address")) or infer_country(location)
            summary = (entry.get("compensation") or {}).get("compensationTierSummary")
            salary_min, salary_max, currency = parse_compensation(summary)

            jobs.append(
                Job(
                    source="ashby",
                    url=entry.get("jobUrl", ""),
                    title=(entry.get("title") or "").strip(),
                    company=self.board.capitalize(),
                    location=location,
                    country=country,
                    description=entry.get("descriptionPlain") or "",
                    posted_at=_parse_date(entry.get("publishedAt")),
                    theme=self.theme,
                    board=self.board,
                    remote=bool(entry.get("isRemote")) or looks_remote(location),
                    salary_min=salary_min,
                    salary_max=salary_max,
                    currency=currency,
                )
            )
        return jobs


def _country_from_address(address: dict | None) -> str | None:
    if not address:
        return None
    postal = address.get("postalAddress") or {}
    # `normalise_country` rather than `.upper()`: boards write "UK", which is
    # not an ISO code — it is "GB" — and the country filter compared with an
    # ISO list. Measured on 2026-09-10: 8 British offers rejected as a foreign
    # country although GB was in the target list.
    return normalise_country(postal.get("addressCountry"))


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        logger.warning("ashby: unparsable date %r", value)
        return None
