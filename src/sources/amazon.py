import logging
from datetime import datetime, timezone

from src.models import Job
from src.sources.base import BaseSource, clean_html, looks_remote

logger = logging.getLogger(__name__)

_API = "https://www.amazon.jobs/en/search.json"
_PAGE_SIZE = 100

# Amazon speaks ISO alpha-3, the database alpha-2.
_ALPHA3_TO_2 = {
    "FRA": "FR", "ESP": "ES", "DEU": "DE", "GBR": "GB", "IRL": "IE",
    "NLD": "NL", "BEL": "BE", "ITA": "IT", "PRT": "PT", "POL": "PL",
    "LUX": "LU", "CHE": "CH", "AUT": "AT", "SWE": "SE", "DNK": "DK",
    "USA": "US", "CAN": "CA", "IND": "IN", "CHN": "CN",
}


class AmazonSource(BaseSource):
    """Amazon's own job search, the one big American with a frank JSON API.

    The country filter is `country`, in ISO alpha-3, and nothing else works.
    `loc_query=France` is silently ignored — it answers 714 openings, sorted by
    relevance, whose first results sit in Bengaluru and Seattle. Reading that
    number as a French corpus would overstate Amazon France by a factor of a
    hundred: `country=FRA` returns six.
    """
    access_tier = "career_site"

    # Searches by keyword: gets the plan's terms every cycle.
    takes_terms = True

    def __init__(self, search_terms: list[str] | None = None,
                 countries: list[str] | None = None, theme: str = "prestige"):
        # A list, not a country: he lives in Barcelona and Amazon hires there
        # as much as in Paris. A single `country` made the Spanish offices
        # invisible, which are the closest to him.
        self.countries = [c.upper() for c in (countries or ["FRA"])]
        self.theme = theme
        self._search_terms = search_terms or ["data engineer"]
        self.name = "amazon"
        self.board = "amazon"

    async def fetch(self) -> list[Job]:
        by_url: dict[str, Job] = {}
        failures = 0

        plans = [(t, c) for t in self._search_terms for c in self.countries]
        for term, country in plans:
            quoted = term.replace(" ", "+")
            try:
                payload = await self._get_json(
                    f"{_API}?base_query={quoted}&country={country}"
                    f"&result_limit={_PAGE_SIZE}"
                )
            except RuntimeError as e:
                failures += 1
                logger.warning("amazon term %r pays %s: %s", term, country, e)
                continue
            for job in self._parse(payload):
                by_url.setdefault(job.url, job)
            await self._polite_pause(0.3)

        if failures == len(plans):
            raise RuntimeError("amazon: every search term failed")
        return list(by_url.values())

    def _parse(self, payload: dict) -> list[Job]:
        jobs: list[Job] = []
        for entry in (payload or {}).get("jobs") or []:
            path = entry.get("job_path") or ""
            if not path:
                continue
            location = entry.get("normalized_location") or entry.get("location") or ""
            jobs.append(
                Job(
                    source="amazon",
                    url=f"https://www.amazon.jobs{path}",
                    title=(entry.get("title") or "").strip(),
                    company="Amazon",
                    location=entry.get("city") or location,
                    country=_ALPHA3_TO_2.get(entry.get("country_code") or ""),
                    # The qualifications carry the years of experience and the
                    # stack: without them the model judges seniority blindly.
                    description=" ".join(filter(None, (
                        clean_html(entry.get("description")),
                        clean_html(entry.get("basic_qualifications")),
                        clean_html(entry.get("preferred_qualifications")),
                    ))),
                    posted_at=_parse_date(entry.get("posted_date")),
                    theme=self.theme,
                    board=self.board,
                    remote=looks_remote(location),
                )
            )
        return jobs


def _parse_date(value: str | None) -> datetime | None:
    """Amazon publishes a human date, "May 21, 2026", not an ISO one."""
    if not value:
        return None
    try:
        return datetime.strptime(value.strip(), "%B %d, %Y").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        logger.warning("amazon: unparsable date %r", value)
        return None
