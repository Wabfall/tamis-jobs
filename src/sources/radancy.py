"""Radancy (TalentBrew) career sites, through their search-results endpoint.

L'Oréal recruits on Radancy (careers.loreal.com). The page's own script calls
`/<lang>/search-jobs/results?...`, which answers JSON whose `results` field is
the rendered result list: one `search-results-list__job-link` per posting,
with its title and place. It searches by keyword (the plan's terms) and by
location; the list has no description, so postings are marked partial.
"""
import html as html_lib
import logging
import re
from urllib.parse import urlencode

from src.geo import infer_country
from src.models import Job
from src.sources.base import BaseSource, looks_remote

logger = logging.getLogger(__name__)

_PER_PAGE = 50
_ROW = re.compile(
    r'<a class="search-results-list__job-link" href="(?P<path>[^"]+)"[^>]*>\s*'
    r'<h3[^>]*>(?P<title>.*?)</h3>\s*(?:<span[^>]*job-location[^>]*>(?P<loc>.*?)</span>)?', re.S)


class RadancySource(BaseSource):
    access_tier = "career_site"

    takes_terms = True

    def __init__(self, host: str, board: str, theme: str, path: str = "en",
                 location: str = "France", search_terms: list[str] | None = None):
        self.host = host
        self.lang = (path or "en").strip("/")
        self.location = location
        self.board = board
        self.theme = theme
        self._search_terms = search_terms or ["data engineer"]
        self.name = f"radancy:{board}"

    def _url(self, term: str) -> str:
        query = urlencode({
            "ActiveFacetID": 0, "CurrentPage": 1, "RecordsPerPage": _PER_PAGE,
            "Distance": 50, "RadiusUnitType": 0, "Keywords": term,
            "Location": self.location, "ShowRadius": "False", "IsPagination": "False",
            "SearchResultsModuleName": "Search Results",
            "SearchFiltersModuleName": "Search Filters",
            "SortCriteria": 0, "SortDirection": 0, "SearchType": 6, "ResultsType": 0,
        })
        return f"https://{self.host}/{self.lang}/search-jobs/results?{query}"

    async def fetch(self) -> list[Job]:
        by_url: dict[str, Job] = {}
        failures = 0
        for term in self._search_terms:
            try:
                payload = await self._get_json(self._url(term))
            except RuntimeError as e:
                failures += 1
                logger.warning("radancy %s term %r: %s", self.board, term, e)
                continue
            for job in self._parse((payload or {}).get("results") or ""):
                by_url.setdefault(job.url, job)
            await self._polite_pause(0.5)
        if failures == len(self._search_terms):
            raise RuntimeError(f"radancy '{self.board}': every search term failed")
        return list(by_url.values())

    def _parse(self, results_html: str) -> list[Job]:
        jobs: list[Job] = []
        for m in _ROW.finditer(results_html):
            title = html_lib.unescape(re.sub(r"<[^>]+>|\s+", " ", m.group("title"))).strip()
            location = html_lib.unescape(re.sub(r"\s+", " ", m.group("loc") or "")).strip()
            job = Job(
                source="radancy",
                url=f"https://{self.host}{m.group('path')}",
                title=title,
                company=self.board.capitalize(),
                location=location,
                country=infer_country(location),
                description="",
                posted_at=None,
                theme=self.theme,
                board=self.board,
                remote=looks_remote(f"{location} {title}"),
            )
            job.description_partial = True
            jobs.append(job)
        return jobs
