"""Avature career sites, read from the server-rendered search results.

TotalEnergies recruits on Avature (jobs.totalenergies.com). There is no public
JSON endpoint: the search page `/<path>/SearchJobs/<keywords>` is rendered on
the server, one `article--result` block per posting, with the country, the
contract and the posting date as list items. Like Workday, it searches by
keyword and gets the plan's terms. The list carries no description, so
postings are marked partial: the model judges a title, a place and a contract.

Note: the host refused connections from some residential networks while
answering the VPS normally (checked 2026-11-28).
"""
import html as html_lib
import logging
import re
from datetime import datetime, timezone
from urllib.parse import quote

import aiohttp

from src.geo import infer_country
from src.models import Job
from src.sources.base import USER_AGENT, BaseSource, looks_remote

logger = logging.getLogger(__name__)

_PER_PAGE = 50
_BLOCK = re.compile(r'class="article article--result"(.*?)(?=class="article article--result"|$)', re.S)
_LINK = re.compile(r'<a class="link" href="(?P<url>[^"]*/JobDetail/[^"]+)"[^>]*>\s*(?P<title>.*?)\s*</a>', re.S)


def _item(block: str, name: str) -> str:
    m = re.search(rf'list-item-{name}">\s*([^<]*?)\s*<', block)
    return html_lib.unescape(m.group(1)).strip() if m else ""


class AvatureSource(BaseSource):
    access_tier = "career_site"

    takes_terms = True

    def __init__(self, host: str, path: str, board: str, theme: str,
                 search_terms: list[str] | None = None):
        self.host = host
        self.path = path.strip("/")
        self.board = board
        self.theme = theme
        self._search_terms = search_terms or ["data engineer"]
        self.name = f"avature:{board}"

    async def fetch(self) -> list[Job]:
        by_url: dict[str, Job] = {}
        failures = 0
        for term in self._search_terms:
            url = (f"https://{self.host}/{self.path}/SearchJobs/{quote(term)}"
                   f"?jobRecordsPerPage={_PER_PAGE}")
            try:
                page = await self._get_text(url)
            except RuntimeError as e:
                failures += 1
                logger.warning("avature %s term %r: %s", self.board, term, e)
                continue
            for job in self._parse(page):
                by_url.setdefault(job.url, job)
            await self._polite_pause(0.5)
        if failures == len(self._search_terms):
            raise RuntimeError(f"avature '{self.board}': every search term failed")
        return list(by_url.values())

    async def _get_text(self, url: str) -> str:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            async with session.get(url, headers={"User-Agent": USER_AGENT}) as r:
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status} for {url}")
                return await r.text()

    def _parse(self, page: str) -> list[Job]:
        jobs: list[Job] = []
        for block in _BLOCK.findall(page):
            link = _LINK.search(block)
            if not link:
                continue
            title = html_lib.unescape(re.sub(r"\s+", " ", link.group("title"))).strip()
            country_name = _item(block, "jobCountry")
            contract = _item(block, "employmentType")
            employer = _item(block, "jobEmployerCompany")
            job = Job(
                source="avature",
                url=link.group("url"),
                title=title,
                company=self.board.capitalize(),
                location=country_name,
                country=infer_country(country_name),
                description=" · ".join(p for p in (contract, employer) if p),
                posted_at=_date(_item(block, "jobCreationDate")),
                theme=self.theme,
                board=self.board,
                remote=looks_remote(title),
            )
            job.description_partial = True
            jobs.append(job)
        return jobs


def _date(value: str):
    try:
        return datetime.strptime(value, "%d-%m-%Y").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
