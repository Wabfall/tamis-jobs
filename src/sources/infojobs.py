"""InfoJobs, the first generalist job board in Spain (developer.infojobs.net).

**Written from the documentation, not checked against a real answer**: no
application was registered on 2026-11-30 (the API answers 401 without one).
As for Adzuna, the first thing to do once `INFOJOBS_CLIENT_ID` and
`INFOJOBS_CLIENT_SECRET` exist is to capture a real response and rework
`_parse` on it.

The offer search is a public operation: HTTP Basic with the application's
client id and secret, no user consent. It is driven by the search plan like
France Travail: one query per term, on the whole of Spain, newest first, over
the last week. The accounts' zones sort what comes back; guessing InfoJobs'
province keys without a key to check them would only lose offers.

The list gives the title, the place, the contract and the minimum
requirements, not the full text: every job is marked partial.
"""
import base64
import logging
import os
from datetime import datetime, timezone
from urllib.parse import urlencode

import aiohttp

from src.models import Job
from src.sources.base import USER_AGENT, BaseSource, clean_html, looks_remote

logger = logging.getLogger(__name__)

_API = "https://api.infojobs.net/api/9/offer"
_PAGE = 50
# `contractType.value` of a self-employed mission.
_CONTRACTOR = {"autonomo", "autónomo", "freelance"}
# `teleworking.value` of a job with no office.
_FULL_REMOTE = {"solo teletrabajo", "teletrabajo"}


class InfoJobsSource(BaseSource):
    access_tier = "official"
    plan_sources = ("infojobs",)

    def __init__(self, client_id: str = "", client_secret: str = "",
                 queries=None, theme: str = "data", max_pages: int = 2):
        self.client_id = client_id or os.getenv("INFOJOBS_CLIENT_ID", "")
        self.client_secret = client_secret or os.getenv("INFOJOBS_CLIENT_SECRET", "")
        self.theme = theme
        self.max_pages = max(1, max_pages)
        self.name = "infojobs"
        self.board = "infojobs"
        self.use_queries(queries or [])

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    async def fetch(self) -> list[Job]:
        if not self.configured:
            raise RuntimeError("infojobs: INFOJOBS_CLIENT_ID / _SECRET missing")
        by_url: dict[str, Job] = {}
        failures = 0
        for query in self.queries:
            if query.country != "ES":
                continue
            try:
                jobs = await self._fetch_query(query)
            except RuntimeError as e:
                failures += 1
                logger.warning("infojobs %r: %s", query.term, e)
                continue
            self.ran.append(query)
            for job in jobs:
                job.query = query.key
                by_url.setdefault(job.url, job)
            await self._polite_pause(0.5)
        if self.queries and failures == len(self.queries):
            raise RuntimeError("infojobs: every query failed — credentials or quota?")
        return list(by_url.values())

    def _url(self, query, page: int) -> str:
        params = {"q": query.term, "maxResults": _PAGE, "page": page,
                  "order": "updated-desc", "sinceDate": "_7_DAYS"}
        return f"{_API}?{urlencode(params)}"

    async def _fetch_query(self, query) -> list[Job]:
        jobs: list[Job] = []
        for page in range(1, self.max_pages + 1):
            payload = await self._get(self._url(query, page))
            items = payload.get("items") or []
            jobs.extend(self._parse(items))
            if page >= int(payload.get("totalPages") or 0) or len(items) < _PAGE:
                break
            await self._polite_pause(0.5)
        return jobs

    async def _get(self, url: str) -> dict:
        """The request, its errors without the credentials: they would end up
        in the logs and the health report."""
        token = base64.b64encode(
            f"{self.client_id}:{self.client_secret}".encode()).decode()
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30)
            ) as session:
                async with session.get(url, headers={
                        "User-Agent": USER_AGENT,
                        "Accept": "application/json",
                        "Authorization": f"Basic {token}"}) as response:
                    if response.status != 200:
                        raise RuntimeError(f"HTTP {response.status}")
                    return await response.json(content_type=None)
        except aiohttp.ClientError as e:
            raise RuntimeError(type(e).__name__) from None

    def _parse(self, items: list) -> list[Job]:
        jobs: list[Job] = []
        for entry in items:
            url = entry.get("link") or ""
            title = clean_html(entry.get("title"))
            if not url or not title:
                continue
            city = (entry.get("city") or "").strip()
            province = _value(entry.get("province"))
            location = ", ".join(dict.fromkeys(filter(None, (city, province))))
            telework = _value(entry.get("teleworking")).lower()
            job = Job(
                source="infojobs",
                url=url,
                title=title,
                company=((entry.get("author") or {}).get("name") or "").strip(),
                location=location,
                # The API only serves Spain.
                country="ES",
                description=clean_html(entry.get("requirementMin")),
                posted_at=_parse_date(entry.get("published") or entry.get("updated")),
                theme=self.theme,
                board=self.board,
                remote=telework in _FULL_REMOTE or looks_remote(title),
            )
            job.description_partial = True
            if _value(entry.get("contractType")).lower() in _CONTRACTOR:
                job.contract = "contractor"
            period = _value(entry.get("salaryPeriod")).lower()
            if period in {"bruto/año", "bruto/ano", "anual"}:
                job.salary_min = _amount(_value(entry.get("salaryMin")))
                job.salary_max = _amount(_value(entry.get("salaryMax")))
                if job.salary_min or job.salary_max:
                    job.currency = "EUR"
            jobs.append(job)
        return jobs


def _value(field) -> str:
    """InfoJobs wraps its dictionary values: {"id": 3, "value": "Barcelona"}."""
    if isinstance(field, dict):
        return str(field.get("value") or "").strip()
    return str(field or "").strip()


def _amount(text: str) -> int | None:
    """"30.000 €" -> 30000; "Sin especificar" -> None."""
    digits = "".join(ch for ch in text if ch.isdigit())
    return int(digits) if digits and int(digits) > 0 else None


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        logger.warning("infojobs: unparsable date %r", value)
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
