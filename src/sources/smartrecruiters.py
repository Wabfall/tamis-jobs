import logging
from datetime import datetime

from src.geo import normalise_country
from src.models import Job
from src.sources.base import BaseSource, clean_html

logger = logging.getLogger(__name__)

_PAGE_SIZE = 100
_MAX_DETAIL_FETCHES = 60


class SmartRecruitersSource(BaseSource):
    """SmartRecruiters splits listing and description across two endpoints.

    The listing carries no description at all, so the full ad requires one
    extra request per posting. Detail fetches are capped and paced.
    """
    access_tier = "official"

    def __init__(self, board: str, theme: str, title_filter=None):
        self.board = board
        self.theme = theme
        # An optional predicate on the title. The budget of detail requests is
        # smaller than the board: spent in publication order, it went on offers
        # the filter then rejects, and the relevant offers arrived at scoring
        # with an empty description.
        self._title_filter = title_filter
        self.name = f"smartrecruiters:{board}"

    async def fetch(self) -> list[Job]:
        base = f"https://api.smartrecruiters.com/v1/companies/{self.board}/postings"
        try:
            payload = await self._get_json(f"{base}?limit={_PAGE_SIZE}&offset=0")
        except RuntimeError as e:
            raise RuntimeError(f"smartrecruiters '{self.board}': {e}") from e

        jobs = self._parse_list(payload)

        for job in self._detail_order(jobs)[:_MAX_DETAIL_FETCHES]:
            posting_id = job.url.rsplit("/", 1)[-1]
            try:
                detail = await self._get_json(f"{base}/{posting_id}")
                job.description = self._parse_detail(detail)
                job.description_partial = not job.description
            except RuntimeError as e:
                # A single unreachable ad must not sink the whole board.
                logger.warning("smartrecruiters detail %s failed: %s", posting_id, e)
            await self._polite_pause(0.3)

        return jobs

    def _detail_order(self, jobs: list[Job]) -> list[Job]:
        """Postings worth describing first, board order preserved within groups."""
        if self._title_filter is None:
            return jobs
        return [j for j in jobs if self._title_filter(j.title)] + [
            j for j in jobs if not self._title_filter(j.title)
        ]

    def _parse_list(self, payload: dict) -> list[Job]:
        jobs: list[Job] = []
        for entry in payload.get("content", []):
            location = entry.get("location") or {}
            city = location.get("city") or ""
            country = normalise_country(location.get("country"))
            company = (entry.get("company") or {}).get("name") or self.board

            jobs.append(
                Job(
                    source="smartrecruiters",
                    # The public posting page, not the API endpoint: this URL is
                    # what reaches Telegram and the generated cover letter.
                    url=(
                        f"https://jobs.smartrecruiters.com/"
                        f"{self.board}/{entry.get('id')}"
                    ),
                    title=(entry.get("name") or "").strip(),
                    company=company,
                    location=city,
                    country=country,
                    # Empty until the detail call — and there is not one for
                    # everyone: the budget is capped. An ad left without a
                    # description must reach the model marked as such,
                    # otherwise it rates an imagined offer.
                    description="",
                    posted_at=_parse_date(entry.get("releasedDate")),
                    theme=self.theme,
                    board=self.board,
                    remote=bool(location.get("remote")),
                )
            )
            jobs[-1].description_partial = True
        return jobs

    def _parse_detail(self, payload: dict) -> str:
        sections = ((payload.get("jobAd") or {}).get("sections") or {})
        parts = [
            clean_html(section.get("text"))
            for section in sections.values()
            if isinstance(section, dict)
        ]
        return " ".join(part for part in parts if part)


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        logger.warning("smartrecruiters: unparsable date %r", value)
        return None
