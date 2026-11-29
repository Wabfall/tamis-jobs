"""Oracle Recruiting Cloud career sites (Candidate Experience), one per tenant.

Hermès recruits on Oracle (talents.hermes.com, site "CX"). The public REST
resource `recruitingCEJobRequisitions` searches by keyword without
authentication; `recruitingCEJobRequisitionDetails` gives the description.
Like Workday, it searches by keyword: it gets the plan's terms every cycle,
and only the postings worth it are described, within a capped budget.
"""
import logging
from datetime import datetime, timezone
from urllib.parse import quote

from src.geo import infer_country, normalise_country
from src.models import Job
from src.sources.base import BaseSource, clean_html, looks_remote

logger = logging.getLogger(__name__)

_PAGE_SIZE = 25
_MAX_DETAIL_FETCHES = 25


class OracleRecruitingSource(BaseSource):
    access_tier = "career_site"

    takes_terms = True

    def __init__(self, host: str, site: str, board: str, theme: str,
                 search_terms: list[str] | None = None, title_filter=None):
        self.host = host
        self.site = site
        self.board = board
        self.theme = theme
        self._search_terms = search_terms or ["data engineer"]
        self._title_filter = title_filter
        self.name = f"oracle:{board}"

    @property
    def _api(self) -> str:
        return f"https://{self.host}/hcmRestApi/resources/latest"

    async def fetch(self) -> list[Job]:
        by_id: dict[str, Job] = {}
        failures = 0
        for term in self._search_terms:
            url = (f"{self._api}/recruitingCEJobRequisitions?onlyData=true"
                   f"&expand=requisitionList&finder=findReqs;siteNumber={self.site},"
                   f"facetsList=NONE,limit={_PAGE_SIZE},keyword={quote(term)}")
            try:
                payload = await self._get_json(url)
            except RuntimeError as e:
                failures += 1
                logger.warning("oracle %s term %r: %s", self.board, term, e)
                continue
            for job_id, job in self._parse_list(payload):
                by_id.setdefault(job_id, job)
            await self._polite_pause(0.3)
        if failures == len(self._search_terms):
            raise RuntimeError(f"oracle '{self.board}/{self.site}': every search term failed")

        ordered = list(by_id.items())
        if self._title_filter is not None:
            ordered = ([item for item in ordered if self._title_filter(item[1].title)]
                       + [item for item in ordered if not self._title_filter(item[1].title)])
        for job_id, job in ordered[:_MAX_DETAIL_FETCHES]:
            await self._add_detail(job_id, job)
            await self._polite_pause(0.3)
        return [job for _, job in ordered]

    def _parse_list(self, payload: dict) -> list[tuple[str, Job]]:
        out = []
        for item in payload.get("items") or []:
            for req in item.get("requisitionList") or []:
                job_id = str(req.get("Id") or "")
                if not job_id:
                    continue
                location = req.get("PrimaryLocation") or ""
                title = (req.get("Title") or "").strip()
                out.append((job_id, Job(
                    source="oracle",
                    url=(f"https://{self.host}/hcmUI/CandidateExperience/fr/sites/"
                         f"{self.site}/job/{job_id}"),
                    title=title,
                    company=self.board.capitalize(),
                    location=location,
                    country=(normalise_country(req.get("PrimaryLocationCountry"))
                             or infer_country(location)),
                    description=clean_html(req.get("ShortDescriptionStr")),
                    posted_at=_date(req.get("PostedDate")),
                    theme=self.theme,
                    board=self.board,
                    remote=looks_remote(f"{location} {title}"),
                )))
        return out

    async def _add_detail(self, job_id: str, job: Job) -> None:
        url = (f"{self._api}/recruitingCEJobRequisitionDetails?expand=all&onlyData=true"
               f"&finder=ById;Id=%22{job_id}%22,siteNumber={self.site}")
        try:
            payload = await self._get_json(url)
        except RuntimeError as e:
            logger.warning("oracle %s detail %s: %s", self.board, job_id, e)
            return
        items = payload.get("items") or []
        if not items:
            return
        detail = items[0]
        parts = [detail.get(k) for k in ("ExternalDescriptionStr",
                                         "ExternalResponsibilitiesStr",
                                         "ExternalQualificationsStr")]
        text = clean_html(" ".join(p for p in parts if p))
        if text:
            job.description = text
        if (detail.get("WorkplaceTypeCode") or "").upper() == "ORA_REMOTE":
            job.remote = True


def _date(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    except ValueError:
        logger.warning("oracle: unparsable date %r", value)
        return None
