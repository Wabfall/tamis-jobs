import logging
from datetime import datetime

from src.geo import infer_country
from src.models import Job
from src.sources.base import BaseSource, clean_html, looks_remote

logger = logging.getLogger(__name__)


class GreenhouseSource(BaseSource):
    access_tier = "official"

    def __init__(self, board: str, theme: str):
        self.board = board
        self.theme = theme
        self.name = f"greenhouse:{board}"

    async def fetch(self) -> list[Job]:
        url = (
            f"https://boards-api.greenhouse.io/v1/boards/{self.board}"
            "/jobs?content=true"
        )
        try:
            payload = await self._get_json(url)
        except RuntimeError as e:
            raise RuntimeError(f"greenhouse board '{self.board}': {e}") from e
        return self._parse(payload)

    def _parse(self, payload: dict) -> list[Job]:
        jobs: list[Job] = []
        for entry in payload.get("jobs", []):
            location = (entry.get("location") or {}).get("name", "") or ""
            remote = looks_remote(location)
            country = infer_country(location)
            if country is None:
                location, country = _from_offices(entry, location)
            jobs.append(
                Job(
                    source="greenhouse",
                    url=entry.get("absolute_url", ""),
                    title=(entry.get("title") or "").strip(),
                    company=entry.get("company_name") or self.board,
                    location=location,
                    country=country,
                    description=clean_html(entry.get("content")),
                    posted_at=_parse_date(
                        entry.get("first_published") or entry.get("updated_at")
                    ),
                    theme=self.theme,
                    board=self.board,
                    remote=remote,
                )
            )
        return jobs


def _from_offices(entry: dict, location: str) -> tuple[str, str | None]:
    """The location and country read from the offices, when the location
    field only names a work mode.

    Cloudflare writes "Hybrid" or "Distributed" there and the cities in
    `offices`: 500 offers a month were set aside as "country:unknown" (users
    audit, 2026-11-30). The first office with a known country decides; the
    location becomes the offices, so zones and costs can read the cities.
    """
    offices = [str(office.get("name") or "").strip()
               for office in entry.get("offices") or []
               if isinstance(office, dict)]
    offices = [name for name in offices if name]
    for name in offices:
        country = infer_country(name)
        if country is not None:
            return "; ".join(offices), country
    return location, None


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        logger.warning("greenhouse: unparsable date %r", value)
        return None
