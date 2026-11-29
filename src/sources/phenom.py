import logging
from datetime import datetime, timezone

from src.models import Job
from src.sources.base import BaseSource, clean_html, looks_remote

logger = logging.getLogger(__name__)

_PAGE_SIZE = 10
_MAX_PAGES = 4

# The country arrives spelled out and in capitals.
_COUNTRY_TO_CODE = {
    "FRANCE": "FR", "SPAIN": "ES", "ESPAGNE": "ES", "GERMANY": "DE",
    "ALLEMAGNE": "DE", "BELGIUM": "BE", "BELGIQUE": "BE", "POLAND": "PL",
    "ROMANIA": "RO", "UNITED KINGDOM": "GB", "NETHERLANDS": "NL",
    "PORTUGAL": "PT", "ITALY": "IT", "ITALIE": "IT", "IRELAND": "IE",
    "LUXEMBOURG": "LU", "SWITZERLAND": "CH", "MOROCCO": "MA", "MAROC": "MA",
    "EGYPT": "EG", "INDIA": "IN", "UNITED STATES": "US",
}


class PhenomSource(BaseSource):
    """Phenom People career sites, one adapter per tenant.

    A fourth ATS family, and the one that opens the large French groups —
    Orange publishes here. The listing page is rendered by JavaScript, which
    is why it first looked unreachable; adding `format=json` to the very same
    search URL returns the whole page model, jobs included.

    The jobs sit deep in that model, under
    `ddoResults.eagerLoadRefineSearch.data.jobs`, and the path is the fragile
    part: it is a page-builder's internal shape, not a published contract.

    Only a teaser of each description is served, so postings are marked
    `description_partial` and the model is told not to invent the rest.
    """
    access_tier = "career_site"

    # Searches by keyword: gets the plan's terms every cycle.
    takes_terms = True

    def __init__(self, host: str, path: str, theme: str, board: str,
                 search_terms: list[str] | None = None):
        self.host = host
        self.path = path.strip("/")
        self.theme = theme
        self.board = board
        self._search_terms = search_terms or ["data engineer"]
        self.name = f"phenom:{board}"

    async def fetch(self) -> list[Job]:
        by_url: dict[str, Job] = {}
        failures = 0

        for term in self._search_terms:
            try:
                for job in await self._fetch_term(term):
                    by_url.setdefault(job.url, job)
            except RuntimeError as e:
                failures += 1
                logger.warning("phenom %s term %r: %s", self.board, term, e)

        if failures == len(self._search_terms):
            raise RuntimeError(
                f"phenom '{self.board}': every search term failed"
            )
        return list(by_url.values())

    async def _fetch_term(self, term: str) -> list[Job]:
        jobs: list[Job] = []
        quoted = term.replace(" ", "%20")
        for page in range(_MAX_PAGES):
            payload = await self._get_json(
                f"https://{self.host}/{self.path}/search-results"
                f"?keywords={quoted}&format=json&from={page * _PAGE_SIZE}&s=1"
            )
            entries = _jobs_in(payload)
            jobs.extend(self._parse(entries))
            if len(entries) < _PAGE_SIZE:
                break
            await self._polite_pause(0.3)
        return jobs

    def _parse(self, entries: list) -> list[Job]:
        jobs: list[Job] = []
        for entry in entries:
            url = entry.get("applyUrl") or ""
            if not url:
                continue
            country = (entry.get("country") or "").upper()
            city = entry.get("city") or ""
            job = Job(
                source="phenom",
                url=url,
                title=(entry.get("title") or "").strip(),
                company=entry.get("company") or self.board,
                location=city,
                country=_COUNTRY_TO_CODE.get(country),
                description=clean_html(entry.get("descriptionTeaser")),
                posted_at=_parse_date(entry.get("dateCreated")),
                theme=self.theme,
                board=self.board,
                remote=looks_remote(f"{city} {entry.get('title', '')}"),
            )
            # A teaser, not an ad: the scoring prompt must know it, otherwise
            # the model rates what it believes it has read.
            job.description_partial = True
            jobs.append(job)
        return jobs


def _jobs_in(payload: dict) -> list:
    """Dig the job list out of the page model, tolerating a reshuffle.

    The documented-looking path is `ddoResults.eagerLoadRefineSearch.data.jobs`,
    but nothing publishes it as a contract. Falling back to a search means a
    rename one level up costs nothing, where a hardcoded path would silently
    return an empty board.
    """
    node = (payload or {}).get("ddoResults", {})
    direct = node.get("eagerLoadRefineSearch", {}).get("data", {}).get("jobs")
    if isinstance(direct, list):
        return direct
    found: list = []

    def walk(obj, depth=0):
        if found or depth > 6:
            return
        if isinstance(obj, dict):
            candidate = obj.get("jobs")
            if isinstance(candidate, list) and candidate and isinstance(
                candidate[0], dict
            ) and "title" in candidate[0]:
                found.extend(candidate)
                return
            for value in obj.values():
                walk(value, depth + 1)
        elif isinstance(obj, list):
            for value in obj[:5]:
                walk(value, depth + 1)

    walk(payload)
    return found


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        logger.warning("phenom: unparsable date %r", value)
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
