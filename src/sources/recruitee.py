"""Recruitee career pages, through the public offers API.

Holded (Barcelona) recruits on Recruitee (holded.recruitee.com); Aubay Spain
too. `GET https://<board>.recruitee.com/api/offers/` returns every published
offer with its description, requirements, city and ISO country, without a key.
Measured from the Mac on 2026-11-29: Holded 7 offers, all in Barcelona.
"""
import logging
from datetime import datetime, timezone

from src.geo import infer_country, normalise_country
from src.models import Job
from src.sources.base import BaseSource, clean_html, looks_remote

logger = logging.getLogger(__name__)


class RecruiteeSource(BaseSource):
    access_tier = "official"

    def __init__(self, board: str, theme: str):
        self.board = board
        self.theme = theme
        self.name = f"recruitee:{board}"

    async def fetch(self) -> list[Job]:
        url = f"https://{self.board}.recruitee.com/api/offers/"
        try:
            payload = await self._get_json(url)
        except RuntimeError as e:
            raise RuntimeError(f"recruitee board '{self.board}': {e}") from e
        return self._parse(payload)

    def _parse(self, payload: dict) -> list[Job]:
        jobs: list[Job] = []
        for entry in payload.get("offers", []):
            if entry.get("status", "published") != "published":
                continue
            city = entry.get("city") or ""
            country_name = entry.get("country") or ""
            location = ", ".join(p for p in (city, country_name) if p) or (
                entry.get("location") or "")
            country = (normalise_country(entry.get("country_code"))
                       or infer_country(location))
            title = (entry.get("title") or "").strip()
            description = "\n\n".join(
                clean_html(entry.get(k)) for k in ("description", "requirements")
                if entry.get(k))
            jobs.append(Job(
                source="recruitee",
                url=entry.get("careers_url") or entry.get("careers_apply_url") or "",
                title=title,
                company=(entry.get("company_name") or self.board.capitalize()).strip(),
                location=location,
                country=country,
                description=description,
                posted_at=_date(entry.get("published_at") or entry.get("created_at")),
                theme=self.theme,
                board=self.board,
                remote=bool(entry.get("remote")) or looks_remote(f"{location} {title}"),
            ))
        return jobs


def _date(value):
    """Recruitee writes "2026-11-10 14:21:41 UTC"."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S UTC").replace(
            tzinfo=timezone.utc)
    except ValueError:
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            logger.warning("recruitee: unparsable date %r", value)
            return None
