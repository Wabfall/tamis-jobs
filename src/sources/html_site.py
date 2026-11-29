import logging
import re

from src.models import Job
from src.sources.base import BaseSource, clean_html, looks_remote

logger = logging.getLogger(__name__)

_MAX_JOBS = 40


class HtmlSiteSource(BaseSource):
    """One company's careers page, read with a regex from the config.

    The last resort, and it is meant to look like one. Every other adapter in
    this project reads a documented or at least stable JSON endpoint; this one
    reads markup, which changes whenever a marketing site is redesigned, with
    no warning and no version.

    It exists because some employers worth watching have no ATS at all — Clever
    Cloud publishes two openings in static HTML — and one opening at the right
    company beats a perfect abstention. The bargain is explicit: a site whose
    pattern stops matching raises rather than reporting an empty board, so a
    redesign shows up in the health report instead of passing for a quiet
    quarter.

    The pattern must provide two named groups, `title` and `url`. Anything
    fancier belongs in a real adapter, not here.
    """
    access_tier = "career_site"

    def __init__(self, company: str, url: str, pattern: str, theme: str = "data",
                 location: str = "", country: str | None = None,
                 snippet_pattern: str = ""):
        self.company = company
        self.url = url
        self.theme = theme
        self.location = location
        self.country = country
        self._pattern = re.compile(pattern, re.I | re.S)
        self._snippet = re.compile(snippet_pattern, re.I | re.S) if snippet_pattern else None
        self.board = _slug(company)
        self.name = f"html:{self.board}"

    async def fetch(self) -> list[Job]:
        html = await self._get_text(self.url)
        matches = list(self._pattern.finditer(html))
        if not matches:
            # An empty result here is indistinguishable from a redesign, so it
            # is treated as the more likely of the two. A company with genuinely
            # no openings should be removed from the config, not left to look
            # like a working source.
            raise RuntimeError(
                f"html '{self.company}': pattern matched nothing — the page "
                f"has probably changed"
            )
        return self._parse(matches, html)[:_MAX_JOBS]

    async def _get_text(self, url: str) -> str:
        import aiohttp

        from src.sources.base import USER_AGENT

        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30)
        ) as session:
            async with session.get(url, headers={"User-Agent": USER_AGENT}) as r:
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status} for {url}")
                return await r.text()

    def _parse(self, matches, html: str) -> list[Job]:
        snippets = (
            [clean_html(m.group(0)) for m in self._snippet.finditer(html)]
            if self._snippet else []
        )
        jobs: list[Job] = []
        for index, match in enumerate(matches):
            fields = match.groupdict()
            title = clean_html(fields.get("title"))
            url = (fields.get("url") or "").replace("&#038;", "&").strip()
            if not title or not url:
                continue
            jobs.append(
                Job(
                    source="html",
                    url=url,
                    title=title,
                    company=self.company,
                    location=self.location,
                    country=self.country,
                    # Aligned by position: the nth snippet describes the nth
                    # opening. Missing one costs a description, never a
                    # mismatched one, because the list is truncated not shifted.
                    description=snippets[index] if index < len(snippets) else "",
                    posted_at=None,
                    theme=self.theme,
                    board=self.board,
                    remote=looks_remote(f"{self.location} {title}"),
                )
            )
        return jobs


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
