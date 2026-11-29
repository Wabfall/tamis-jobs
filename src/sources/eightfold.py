import logging
from datetime import datetime, timezone

from src.geo import infer_country
from src.models import Job
from src.sources.base import BaseSource, clean_html, looks_remote

logger = logging.getLogger(__name__)

_PAGE_SIZE = 50
_MAX_PAGES = 2
_MAX_DETAIL_FETCHES = 40


class EightfoldSource(BaseSource):
    """Eightfold AI career sites, one adapter per tenant.

    A third ATS family alongside Greenhouse and Workday, and the one Netflix
    publishes on.

    The listing declares a `job_description` field and always leaves it empty,
    which is worse than not declaring it: reading the listing alone yields
    postings that look complete and carry nothing. The description lives behind
    one call per posting, so the detail budget is capped and spent on the
    titles in scope first, as with Workday and SmartRecruiters.

    Not every tenant is open: Microsoft answers `Not authorized for PCSX` on
    the same endpoint, with HTTP 200. A locked tenant is a wrong target, not a
    bug — but it must be loud rather than look like an empty board.
    """
    access_tier = "career_site"

    # Searches by keyword: gets the plan's terms every cycle.
    takes_terms = True

    def __init__(self, host: str, domain: str, theme: str,
                 board: str = "", search_terms: list[str] | None = None,
                 title_filter=None):
        self.host = host
        self.domain = domain
        self.theme = theme
        self.board = board or domain.split(".")[0]
        self._search_terms = search_terms or ["data engineer"]
        self._title_filter = title_filter
        self.name = f"eightfold:{self.board}"
        # Newer tenants (Kering) close the old `api/apply/v2` and serve the
        # same positions through `api/pcsx`; set on the first refusal.
        self._pcsx = False

    async def fetch(self) -> list[Job]:
        by_url: dict[str, Job] = {}
        failures = 0

        for term in self._search_terms:
            try:
                for job in await self._fetch_term(term):
                    by_url.setdefault(job.url, job)
            except RuntimeError as e:
                failures += 1
                logger.warning("eightfold %s term %r: %s", self.board, term, e)

        if failures == len(self._search_terms):
            raise RuntimeError(
                f"eightfold '{self.board}': every search term failed — the "
                f"tenant may be locked"
            )

        jobs = list(by_url.values())
        for job in self._detail_order(jobs)[:_MAX_DETAIL_FETCHES]:
            await self._add_detail(job)
            await self._polite_pause(0.3)
        return jobs

    def _detail_order(self, jobs: list[Job]) -> list[Job]:
        if self._title_filter is None:
            return jobs
        return [j for j in jobs if self._title_filter(j.title)] + [
            j for j in jobs if not self._title_filter(j.title)
        ]

    async def _add_detail(self, job: Job):
        position_id = job.url.rstrip("/").rsplit("/", 1)[-1]
        if self._pcsx:
            try:
                payload = await self._get_json(
                    f"https://{self.host}/api/pcsx/position_details"
                    f"?position_id={position_id}&domain={self.domain}&hl=en"
                )
            except RuntimeError as e:
                logger.warning("eightfold pcsx detail %s failed: %s", position_id, e)
                return
            data = (payload or {}).get("data") or {}
            job.description = clean_html(data.get("jobDescription"))
            job.description_partial = not job.description
            return
        try:
            payload = await self._get_json(
                f"https://{self.host}/api/apply/v2/jobs/{position_id}"
                f"?domain={self.domain}"
            )
        except RuntimeError as e:
            logger.warning("eightfold detail %s failed: %s", position_id, e)
            return
        job.description = clean_html((payload or {}).get("job_description"))
        job.description_partial = not job.description

    async def _fetch_term(self, term: str) -> list[Job]:
        if not self._pcsx:
            try:
                return await self._fetch_term_v2(term)
            except RuntimeError as e:
                logger.info("eightfold %s: v2 refused (%s), trying pcsx", self.board, e)
                self._pcsx = True
        return await self._fetch_term_pcsx(term)

    async def _fetch_term_pcsx(self, term: str) -> list[Job]:
        jobs: list[Job] = []
        quoted = term.replace(" ", "%20")
        for page in range(_MAX_PAGES):
            payload = await self._get_json(
                f"https://{self.host}/api/pcsx/search?domain={self.domain}"
                f"&query={quoted}&start={page * _PAGE_SIZE}&num={_PAGE_SIZE}"
            )
            if not isinstance(payload, dict) or payload.get("message") or "data" not in payload:
                # Locked like on v2: a 200 without data is a refusal, not an
                # empty board.
                message = payload.get("message") if isinstance(payload, dict) else payload
                raise RuntimeError(f"pcsx refused: {message!r}")
            positions = (payload.get("data") or {}).get("positions") or []
            jobs.extend(self._parse_pcsx(positions))
            if len(positions) < _PAGE_SIZE:
                break
            await self._polite_pause(0.3)
        return jobs

    def _parse_pcsx(self, positions: list) -> list[Job]:
        jobs: list[Job] = []
        for entry in positions:
            path = entry.get("positionUrl") or ""
            if not path:
                continue
            places = entry.get("locations") or []
            location = places[0] if places else ""
            mode = (entry.get("workLocationOption") or "").lower()
            job = Job(
                source="eightfold",
                url=f"https://{self.host}{path}",
                title=(entry.get("name") or "").strip(),
                company=self.board,
                location=location,
                country=infer_country(location),
                description="",
                posted_at=_parse_timestamp(entry.get("postedTs") or entry.get("creationTs")),
                theme=self.theme,
                board=self.board,
                remote=mode == "remote" or looks_remote(location),
            )
            job.description_partial = True
            jobs.append(job)
        return jobs

    async def _fetch_term_v2(self, term: str) -> list[Job]:
        jobs: list[Job] = []
        for page in range(_MAX_PAGES):
            quoted = term.replace(" ", "%20")
            payload = await self._get_json(
                f"https://{self.host}/api/apply/v2/jobs"
                f"?domain={self.domain}&start={page * _PAGE_SIZE}"
                f"&num={_PAGE_SIZE}&query={quoted}"
            )
            if isinstance(payload, dict) and payload.get("message"):
                # A locked tenant answers 200 with a message and no positions.
                raise RuntimeError(str(payload["message"]))
            positions = (payload or {}).get("positions") or []
            jobs.extend(self._parse(positions))
            if len(positions) < _PAGE_SIZE:
                break
            await self._polite_pause(0.3)
        return jobs

    def _parse(self, positions: list) -> list[Job]:
        jobs: list[Job] = []
        for entry in positions:
            location = entry.get("location") or ""
            url = entry.get("canonicalPositionUrl") or ""
            if not url:
                continue
            jobs.append(
                Job(
                    source="eightfold",
                    url=url,
                    title=(entry.get("name") or "").strip(),
                    company=self.board,
                    location=location,
                    country=infer_country(location),
                    # Always empty in the list: filled in by _add_detail.
                    description="",
                    posted_at=_parse_timestamp(entry.get("t_create")),
                    theme=self.theme,
                    board=self.board,
                    remote=looks_remote(location),
                )
            )
            jobs[-1].description_partial = True
        return jobs


def _parse_timestamp(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        logger.warning("eightfold: unparsable timestamp %r", value)
        return None
