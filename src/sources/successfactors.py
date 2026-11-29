import logging
from datetime import datetime, timezone

from src.geo import infer_country
from src.models import Job
from src.sources.base import BaseSource, looks_remote

logger = logging.getLogger(__name__)

_PAGE_SIZE = 20
_MAX_PAGES = 3


class SuccessFactorsSource(BaseSource):
    """SAP SuccessFactors career sites, one adapter per tenant.

    A fifth ATS family, and the one several large European groups publish on.
    The search page is rendered by JavaScript and looked unreachable until the
    endpoint answered `405` to a GET — a method complaint, which means the path
    exists. It takes a POST, and its own error then named the missing field:
    `locale cannot be null`.

    What it will not give is a description, on any endpoint. There is no detail
    route, and the public job page is JavaScript too. Postings therefore carry
    a title, a place, a contract and a date, and nothing else, so every one of
    them is marked `description_partial` — the model has to be told it is
    judging a title, or it will invent the rest.

    That makes this a discovery source, deliberately: it says "this employer
    has this opening, go and look", which for a group that appears nowhere else
    is worth more than silence.
    """
    access_tier = "career_site"

    # Searches by keyword: gets the plan's terms every cycle.
    takes_terms = True

    def __init__(self, host: str, theme: str, board: str, locale: str = "fr_FR",
                 search_terms: list[str] | None = None):
        self.host = host
        self.locale = locale
        self.theme = theme
        self.board = board
        self._search_terms = search_terms or ["data engineer"]
        self.name = f"successfactors:{board}"

    async def fetch(self) -> list[Job]:
        by_url: dict[str, Job] = {}
        failures = 0

        for term in self._search_terms:
            try:
                for job in await self._fetch_term(term):
                    by_url.setdefault(job.url, job)
            except RuntimeError as e:
                failures += 1
                logger.warning("successfactors %s term %r: %s", self.board, term, e)

        if failures == len(self._search_terms):
            raise RuntimeError(
                f"successfactors '{self.board}': every search term failed — "
                f"the tenant may be closed"
            )
        return list(by_url.values())

    async def _fetch_term(self, term: str) -> list[Job]:
        jobs: list[Job] = []
        for page in range(_MAX_PAGES):
            payload = await self._post_json(
                f"https://{self.host}/services/recruiting/v1/jobs",
                {
                    "keyword": term,
                    "locale": self.locale,
                    "limit": _PAGE_SIZE,
                    "offset": page * _PAGE_SIZE,
                },
            )
            entries = (payload or {}).get("jobSearchResult") or []
            jobs.extend(self._parse(entries))
            if len(entries) < _PAGE_SIZE:
                break
            await self._polite_pause(0.3)
        return jobs

    def _parse(self, entries: list) -> list[Job]:
        jobs: list[Job] = []
        for entry in entries:
            data = entry.get("response") or entry
            job_id = data.get("id")
            if not job_id:
                continue
            # `jobLocationShort` is a list of "Country-City", sometimes several
            # when a job is open on several sites.
            places = data.get("jobLocationShort") or []
            place = (places[0] if places else "").strip()
            country_name, _, city = place.partition("-")

            job = Job(
                source="successfactors",
                url=f"https://{self.host}/job/{job_id}/",
                title=(data.get("unifiedStandardTitle") or "").strip(),
                company=self.board,
                location=city.strip() or place,
                country=infer_country(country_name),
                description="",
                posted_at=_parse_date(data.get("unifiedStandardStart")),
                theme=self.theme,
                board=self.board,
                remote=looks_remote(place),
            )
            # No endpoint returns the description: the model judges a title,
            # and it must know it.
            job.description_partial = True
            if len(places) > 1:
                job.also_in = [p.strip() for p in places[1:]]
            jobs.append(job)
        return jobs


def _parse_date(value: str | None) -> datetime | None:
    """The date arrives as dd/mm/yyyy, not as ISO."""
    if not value:
        return None
    try:
        return datetime.strptime(str(value).strip(), "%d/%m/%Y").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        logger.warning("successfactors: unparsable date %r", value)
        return None
