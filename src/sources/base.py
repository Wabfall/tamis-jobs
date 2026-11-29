import asyncio
import html
import logging
import re
from abc import ABC, abstractmethod

import aiohttp

from src.models import Job

logger = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")
_REMOTE_MARKERS = ("remote", "anywhere", "worldwide", "work from home")

USER_AGENT = "job-hunter/1.0 (personal job alerting bot)"

# How a source reaches its offers, which decides where it may run.
# - official: an API or a feed published for others to read (Greenhouse's job
#   board API, an RSS feed, France Travail's API);
# - career_site: the undocumented JSON behind an employer's own careers site;
# - scraping: a job board's own database, or a site whose terms forbid it.
# A hosted service only runs `official`; a self-hosted instance chooses
# (`sources.allowed_tiers`).
OFFICIAL = "official"
CAREER_SITE = "career_site"
SCRAPING = "scraping"
ACCESS_TIERS = (OFFICIAL, CAREER_SITE, SCRAPING)
HOSTED_TIERS = (OFFICIAL,)


def clean_html(raw: str | None) -> str:
    """Unescape (twice — Greenhouse double-escapes), strip tags, collapse space."""
    if not raw:
        return ""
    text = html.unescape(html.unescape(raw))
    text = _TAG_RE.sub(" ", text)
    return " ".join(text.split())


def looks_remote(location: str) -> bool:
    low = (location or "").lower()
    return any(marker in low for marker in _REMOTE_MARKERS)


class SourceBlocked(RuntimeError):
    """The source is rate-limited or refused rather than broken: expected and
    frequent for some boards, so it shows in the health report and never
    sends a notification."""


class RateLimited(RuntimeError):
    """HTTP 429: the board asks us to slow down. `retry_after` in seconds,
    from the header when the server gives one."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def _retry_after(response) -> float | None:
    try:
        return float(response.headers.get("Retry-After", ""))
    except (TypeError, ValueError):
        return None


class BaseSource(ABC):
    """One job board. Implementations must not raise for empty results."""

    name: str = "base"
    # One of ACCESS_TIERS. Every concrete source declares its own; a test
    # refuses a source that forgets.
    access_tier: str = ""
    # The query ids (`search_plan.Query.source`) a source driven by the search
    # plan serves. Empty: the source is not driven. A driven source gets its
    # queries every cycle (`use_queries`), and is not queried when it has none.
    plan_sources: tuple[str, ...] = ()
    # True for boards that search by keyword (Workday, Phenom...): they get the
    # plan's most requested terms every cycle.
    takes_terms: bool = False

    def use_queries(self, queries) -> None:
        """This cycle's queries. `ran` will tell those that ran."""
        self.queries = list(queries)
        self.ran = []

    def use_terms(self, terms) -> None:
        if terms:
            self._search_terms = list(terms)

    @abstractmethod
    async def fetch(self) -> list[Job]:
        ...

    async def _get_json(self, url: str, timeout: int = 30):
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout)
        ) as session:
            async with session.get(url, headers=headers) as response:
                if response.status == 429:
                    raise RateLimited(f"HTTP 429 for {url}", _retry_after(response))
                if response.status != 200:
                    raise RuntimeError(f"HTTP {response.status} for {url}")
                return await response.json(content_type=None)

    async def _post_json(self, url: str, payload: dict, timeout: int = 30):
        """POST a JSON body and read a JSON reply.

        Workday's public endpoint takes its search criteria in the body, so a
        GET-only client cannot reach it at all.
        """
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout)
        ) as session:
            async with session.post(url, headers=headers, json=payload) as response:
                if response.status == 429:
                    raise RateLimited(f"HTTP 429 for {url}", _retry_after(response))
                if response.status != 200:
                    raise RuntimeError(f"HTTP {response.status} for {url}")
                return await response.json(content_type=None)

    async def _polite_pause(self, seconds: float = 0.5):
        await asyncio.sleep(seconds)
