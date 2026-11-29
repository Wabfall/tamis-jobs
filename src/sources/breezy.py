"""Breezy HR career portals, through the public `/json?verbose=true` feed.

Betclic recruits on Breezy (betclic-group.breezy.hr): the biggest data
organisation in French betting, with roles that allow living in another city
and coming to Bordeaux a few days a month. `verbose=true` adds each posting's
description, so offers are not partial.
"""
import logging
from datetime import datetime

from src.geo import infer_country, normalise_country
from src.models import Job
from src.sources.base import BaseSource, clean_html, looks_remote

logger = logging.getLogger(__name__)


class BreezySource(BaseSource):
    access_tier = "official"

    def __init__(self, board: str, theme: str):
        self.board = board
        self.theme = theme
        self.name = f"breezy:{board}"

    async def fetch(self) -> list[Job]:
        url = f"https://{self.board}.breezy.hr/json?verbose=true"
        try:
            payload = await self._get_json(url)
        except RuntimeError as e:
            raise RuntimeError(f"breezy board '{self.board}': {e}") from e
        return self._parse(payload)

    def _parse(self, payload) -> list[Job]:
        jobs: list[Job] = []
        for entry in payload or []:
            place = entry.get("location") or {}
            location = place.get("name") or ""
            country = (normalise_country((place.get("country") or {}).get("id"))
                       or infer_country(location))
            mode = ((place.get("remote_details") or {}).get("value") or "").lower()
            title = (entry.get("name") or "").strip()
            company = (entry.get("company") or {}).get("name") or self.board
            jobs.append(Job(
                source="breezy",
                url=entry.get("url") or "",
                title=title,
                company=company,
                location=location,
                country=country,
                description=clean_html(entry.get("description")),
                posted_at=_date(entry.get("published_date")),
                theme=self.theme,
                board=self.board,
                # `is_remote` is also true for hybrid roles: only a fully
                # remote posting counts as remote.
                remote=mode == "remote" or looks_remote(f"{location} {title}"),
            ))
        return jobs


def _date(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        logger.warning("breezy: unparsable date %r", value)
        return None
