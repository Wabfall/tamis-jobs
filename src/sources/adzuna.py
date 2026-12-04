import logging
import os
from datetime import datetime, timezone
from urllib.parse import urlencode

import aiohttp

from src.geo import infer_country
from src.models import Job
from src.sources.base import USER_AGENT, BaseSource, clean_html, looks_remote

logger = logging.getLogger(__name__)

_API = "https://api.adzuna.com/v1/api/jobs/{cc}/search/{page}"
_PAGE = 50

# The countries the plan opened and Adzuna serves, as its URL writes them.
# Not Portugal: Adzuna has no Portuguese site. Not France: France Travail,
# WTTJ and Free-Work cover it first-hand, and Adzuna would only add copies.
COUNTRIES = {"GB": "gb", "DE": "de", "NL": "nl", "IT": "it", "ES": "es",
             "BE": "be"}
# The currency of each site's salaries.
_CURRENCY = {"GB": "GBP"}


class AdzunaSource(BaseSource):
    """Adzuna, the aggregator with a documented API (developer.adzuna.com).

    One adapter for six of the opened countries. Its value is the reach: it
    gathers the national boards (Reed, Totaljobs, StepStone, InfoJobs...) that
    would each need an adapter of their own.

    **Written from the documentation, not checked against a real answer**: no
    key existed on 2026-11-08 (ported to the current plan on 2026-11-30, still
    without a key) (the API answers 400 without `app_id`). As for
    France Travail, the first thing to do once the key exists is to capture a
    real response and rework `_parse` on it.

    Two things it does not give: the full text (the search returns a snippet,
    so every job is marked partial) and a reliable salary (`salary_is_predicted`
    marks Adzuna's own estimate, which is dropped: the scoring model makes its
    own and says so).
    """

    access_tier = "official"
    plan_sources = ("adzuna",)

    def __init__(self, app_id: str = "", app_key: str = "", queries=None,
                 theme: str = "data", max_pages: int = 2, max_days_old: int = 7):
        self.app_id = app_id or os.getenv("ADZUNA_APP_ID", "")
        self.app_key = app_key or os.getenv("ADZUNA_APP_KEY", "")
        self.theme = theme
        self.max_pages = max(1, max_pages)
        self.max_days_old = max_days_old
        self.name = "adzuna"
        self.board = "adzuna"
        self.use_queries(queries or [])

    @property
    def configured(self) -> bool:
        return bool(self.app_id and self.app_key)

    async def fetch(self) -> list[Job]:
        by_url: dict[str, Job] = {}
        failures = 0
        for query in self.queries:
            if query.country not in COUNTRIES:
                continue
            try:
                jobs = await self._fetch_query(query)
            except RuntimeError as e:
                failures += 1
                logger.warning("adzuna %r @ %s: %s", query.term, query.country, e)
                continue
            self.ran.append(query)
            for job in jobs:
                job.query = query.key
                by_url.setdefault(job.url, job)
        if self.queries and failures == len(self.queries):
            raise RuntimeError("adzuna: every query failed — key or quota?")
        return list(by_url.values())

    def _url(self, query, page: int) -> str:
        params = {"app_id": self.app_id, "app_key": self.app_key,
                  "what": query.term, "results_per_page": _PAGE,
                  "max_days_old": self.max_days_old, "sort_by": "date",
                  "content-type": "application/json"}
        return _API.format(cc=COUNTRIES[query.country], page=page) + "?" + \
            urlencode(params)

    async def _fetch_query(self, query) -> list[Job]:
        jobs: list[Job] = []
        for page in range(1, self.max_pages + 1):
            payload = await self._get(self._url(query, page))
            results = payload.get("results") or []
            jobs.extend(self._parse(results, query.country))
            if len(results) < _PAGE:
                break
            await self._polite_pause(0.5)
        return jobs

    async def _get(self, url: str) -> dict:
        """`_get_json` without the URL in its errors: the URL carries the key,
        and the error ends up in the logs and the health report."""
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30)
            ) as session:
                async with session.get(url, headers={
                        "User-Agent": USER_AGENT,
                        "Accept": "application/json"}) as response:
                    if response.status != 200:
                        raise RuntimeError(f"HTTP {response.status}")
                    return await response.json(content_type=None)
        except aiohttp.ClientError as e:
            raise RuntimeError(type(e).__name__) from None

    def _parse(self, results: list, country: str) -> list[Job]:
        jobs: list[Job] = []
        for entry in results:
            url = entry.get("redirect_url") or ""
            title = clean_html(entry.get("title"))
            if not url or not title:
                continue
            location = entry.get("location") or {}
            # `area` runs from the country down: ["UK", "London", "Central
            # London"]. Its second level is the city or the region; the display
            # name starts with the finest level, which `city_key` would miss.
            area = [a for a in (location.get("area") or []) if a]
            place = ", ".join(reversed(area[1:3])) if len(area) > 1 else \
                (location.get("display_name") or "")
            job = Job(
                source="adzuna",
                url=url,
                title=title,
                company=((entry.get("company") or {}).get("display_name") or "").strip(),
                location=place,
                country=country or infer_country(place),
                description=clean_html(entry.get("description")),
                posted_at=_parse_date(entry.get("created")),
                theme=self.theme,
                board=self.board,
                remote=looks_remote(title) or looks_remote(place),
            )
            job.description_partial = True
            if entry.get("contract_type") == "contract":
                job.contract = "contractor"
            if str(entry.get("salary_is_predicted")) != "1":
                job.salary_min = _int_or_none(entry.get("salary_min"))
                job.salary_max = _int_or_none(entry.get("salary_max"))
                if job.salary_min or job.salary_max:
                    job.currency = _CURRENCY.get(country, "EUR")
            jobs.append(job)
        return jobs


def _int_or_none(value) -> int | None:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        logger.warning("adzuna: unparsable date %r", value)
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
