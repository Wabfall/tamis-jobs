import logging
from datetime import datetime, timezone

from src.geo import infer_country
from src.models import Job
import asyncio
import time

from src.sources.base import BaseSource, RateLimited, clean_html, looks_remote

logger = logging.getLogger(__name__)

# Workday caps the page at 20, whatever value is asked.
_PAGE_SIZE = 20
# Workday throttles per IP across all its tenants (measured 2026-11-28: with
# 12 tenants, every call answered 429). Details are therefore only fetched
# for postings whose title is in scope, fewer of them, more slowly; a 429
# stops this tenant's details for the cycle instead of hammering on.
_MAX_DETAIL_FETCHES = 10
_DETAIL_PAUSE_S = 0.0
_RETRY_WAIT_S = 30
# Shared by every tenant: the limit is Workday's, per IP, not per tenant
# (2026-11-28: retrying one tenant still got 429 while the next one fired).
_MIN_INTERVAL_S = 4.0
_last_call = 0.0
_lock = asyncio.Lock()


async def _pace() -> None:
    global _last_call
    async with _lock:
        wait = _MIN_INTERVAL_S - (time.monotonic() - _last_call)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_call = time.monotonic()


class WorkdaySource(BaseSource):
    """Workday's public career sites, one adapter for every tenant.

    Workday is to large corporations what Greenhouse is to startups: one URL
    shape, hundreds of employers. It is how Airbus, Salesforce, Adobe and
    Nvidia publish, none of which the four startup ATS reach.

    Two calls per posting, as with SmartRecruiters: the listing carries no
    description. Unlike SmartRecruiters, the listing cannot be walked whole —
    a tenant holds hundreds of openings (Airbus 745, Nvidia 1549) and 20 per
    page would cost dozens of requests every six hours for a corpus that is
    almost entirely out of scope. The search terms narrow it server-side
    instead, and the title filter decides which of the survivors deserve the
    second call.
    """
    access_tier = "career_site"

    # Searches by keyword: gets the plan's terms every cycle.
    takes_terms = True

    def __init__(self, tenant: str, site: str, theme: str, dc: str = "wd1",
                 search_terms: list[str] | None = None, title_filter=None,
                 countries: list[str] | None = None):
        self.tenant = tenant
        # ISO2 codes: the tenant is searched only there (see `_country_facets`).
        self.countries = {c.upper() for c in countries or []}
        self.site = site
        self.dc = dc
        self.theme = theme
        self.board = tenant
        self._search_terms = search_terms or ["data engineer"]
        self._title_filter = title_filter
        self.name = f"workday:{tenant}"

    @property
    def _base(self) -> str:
        return (
            f"https://{self.tenant}.{self.dc}.myworkdayjobs.com"
            f"/wday/cxs/{self.tenant}/{self.site}"
        )

    async def fetch(self) -> list[Job]:
        by_path: dict[str, Job] = {}
        failures = 0

        facets = await self._country_facets() if self.countries else {}
        for term in self._search_terms:
            body = {"limit": _PAGE_SIZE, "offset": 0, "searchText": term}
            if facets:
                body["appliedFacets"] = facets
            try:
                await _pace()
                try:
                    payload = await self._post_json(f"{self._base}/jobs", body)
                except RateLimited as e:
                    await asyncio.sleep(min(e.retry_after or _RETRY_WAIT_S, 60))
                    await _pace()
                    payload = await self._post_json(f"{self._base}/jobs", body)
            except RuntimeError as e:
                # One dud search term must not lose the others. Only a tenant
                # that fails on every one of them is actually broken — a 404
                # or a 422 there means the tenant or site slug is wrong.
                failures += 1
                logger.warning("workday %s term %r: %s", self.tenant, term, e)
                continue
            for job in self._parse_list(payload):
                by_path.setdefault(job.url, job)
            await self._polite_pause(0.3)

        if failures == len(self._search_terms):
            raise RuntimeError(
                f"workday '{self.tenant}/{self.site}': every search term failed"
            )

        jobs = list(by_path.values())
        for job in self._detail_order(jobs)[:_MAX_DETAIL_FETCHES]:
            if not await self._add_detail(job):
                break
            await self._polite_pause(_DETAIL_PAUSE_S)
        return jobs

    async def _country_facets(self) -> dict[str, list[str]]:
        """{facet parameter: [ids]} restricting the search to `countries`.

        A global tenant (HP, Novartis, Pfizer...) answers a term with its top
        twenty worldwide: its Spanish hub never showed (0 to 4 offers in Spain
        out of 40, 2026-11-30). Workday lists the countries as a
        `locationCountry` facet, nested under `locationMainGroup` on some
        tenants; the ids are read from the tenant rather than hard-coded. No
        facet found: the world, as before, and a warning.
        """
        try:
            await _pace()
            payload = await self._post_json(
                f"{self._base}/jobs", {"limit": 1, "offset": 0, "searchText": ""})
        except RuntimeError as e:
            logger.warning("workday %s: facets unavailable (%s)", self.tenant, e)
            return {}
        by_country: dict[str, list[str]] = {}
        by_site: dict[str, list[str]] = {}

        def walk(facets) -> None:
            for facet in facets or []:
                if not isinstance(facet, dict):
                    continue
                parameter = facet.get("facetParameter") or ""
                kind = parameter.lower()
                for value in facet.get("values") or []:
                    if not isinstance(value, dict):
                        continue
                    if "facetParameter" in value:
                        walk([value])
                        continue
                    target = by_country if "country" in kind else \
                        by_site if kind == "locations" else None
                    if target is None:
                        continue
                    code = infer_country(str(value.get("descriptor") or ""))
                    if code in self.countries and value.get("id"):
                        target.setdefault(parameter, []).append(value["id"])

        walk(payload.get("facets"))
        # AstraZeneca, Roche or Nike only list their sites ("Spain -
        # Barcelona", "Madrid"): the sites in the country stand in for it.
        found = by_country or by_site
        if not found:
            logger.warning("workday %s: no country facet for %s, searching "
                           "the whole tenant", self.tenant, sorted(self.countries))
        return found

    def _detail_order(self, jobs: list[Job]) -> list[Job]:
        """Postings worth describing first, listing order kept within groups."""
        if self._title_filter is None:
            return jobs
        # Only in-scope titles: an out-of-scope posting is set aside on its
        # title anyway, describing it spent the tenant's request budget.
        return [j for j in jobs if self._title_filter(j.title)]

    def _parse_list(self, payload: dict) -> list[Job]:
        jobs: list[Job] = []
        for entry in payload.get("jobPostings") or []:
            path = entry.get("externalPath") or ""
            if not path:
                continue
            location = entry.get("locationsText") or ""
            jobs.append(
                Job(
                    source="workday",
                    # The public posting page, not the cxs endpoint: this URL
                    # is what reaches Telegram and the application letter.
                    url=(
                        f"https://{self.tenant}.{self.dc}.myworkdayjobs.com"
                        f"/en-US/{self.site}{path}"
                    ),
                    title=(entry.get("title") or "").strip(),
                    company=self.tenant,
                    location=location,
                    country=infer_country(location),
                    description="",
                    posted_at=None,
                    theme=self.theme,
                    board=self.board,
                    remote=looks_remote(location),
                )
            )
            # The detail is not guaranteed: budget capped at 40, and a call can
            # fail. Until it has arrived, the ad only carries its title and
            # must tell the model so.
            jobs[-1].description_partial = True
        return jobs

    async def _add_detail(self, job: Job) -> bool:
        """Fills the posting's detail. False when the tenant throttles: the
        caller stops describing for this cycle."""
        path = job.url.split(self.site, 1)[-1]
        await _pace()
        try:
            payload = await self._get_json(f"{self._base}{path}")
        except RateLimited as e:
            logger.warning("workday %s: throttled on details, stopping — %s", self.tenant, e)
            return False
        except RuntimeError as e:
            # A single unreachable ad must not sink the whole tenant.
            logger.warning("workday detail %s failed: %s", path, e)
            return True

        info = payload.get("jobPostingInfo") or {}
        job.description = clean_html(info.get("jobDescription"))
        job.description_partial = not job.description
        job.posted_at = _parse_date(info.get("startDate"))

        # `country` arrives as an object here and as a bare string elsewhere.
        country = info.get("country")
        if isinstance(country, dict):
            country = country.get("descriptor")
        resolved = infer_country(country or "") or infer_country(
            info.get("location") or ""
        )
        if resolved:
            job.country = resolved

        if info.get("remoteType"):
            job.remote = looks_remote(str(info["remoteType"]))
        return True


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        logger.warning("workday: unparsable date %r", value)
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
