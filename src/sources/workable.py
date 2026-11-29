"""Workable career pages, through the public widget endpoint.

Hugging Face recruits on Workable (apply.workable.com/huggingface). The widget
endpoint is what embedded job lists call; with `details=true` it also returns
each description, so postings are not partial.
"""
import asyncio
import logging
import time
from datetime import datetime, timezone

from src.geo import infer_country, normalise_country
from src.models import Job
from src.sources.base import BaseSource, RateLimited, clean_html, looks_remote

logger = logging.getLogger(__name__)


# Workable throttles per IP across accounts, harder after 404s: boards are
# spaced out and a 429 is retried once after a pause.
_MIN_INTERVAL_S = 4.0
_RETRY_WAIT_S = 30
_last_call = 0.0


class WorkableSource(BaseSource):
    access_tier = "career_site"

    def __init__(self, board: str, theme: str):
        self.board = board
        self.theme = theme
        self.name = f"workable:{board}"

    async def fetch(self) -> list[Job]:
        url = (f"https://apply.workable.com/api/v1/widget/accounts/{self.board}"
               "?details=true")
        global _last_call
        wait = _MIN_INTERVAL_S - (time.monotonic() - _last_call)
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            try:
                payload = await self._get_json(url)
            except RateLimited as e:
                await asyncio.sleep(min(e.retry_after or _RETRY_WAIT_S, 60))
                payload = await self._get_json(url)
        except RuntimeError as e:
            raise RuntimeError(f"workable board '{self.board}': {e}") from e
        finally:
            _last_call = time.monotonic()
        return self._parse(payload)

    def _parse(self, payload: dict) -> list[Job]:
        jobs: list[Job] = []
        for entry in payload.get("jobs", []):
            places = entry.get("locations") or []
            first = places[0] if places else {}
            city = first.get("city") or entry.get("city") or ""
            country_name = first.get("country") or entry.get("country") or ""
            location = ", ".join(part for part in (city, country_name) if part)
            country = (normalise_country(first.get("countryCode"))
                       or infer_country(location or country_name))
            title = (entry.get("title") or "").strip()
            jobs.append(Job(
                source="workable",
                url=entry.get("url") or entry.get("shortlink") or "",
                title=title,
                company=self.board.capitalize(),
                location=location,
                country=country,
                description=clean_html(entry.get("description")),
                posted_at=_date(entry.get("published_on") or entry.get("created_at")),
                theme=self.theme,
                board=self.board,
                remote=bool(entry.get("telecommuting")) or looks_remote(f"{location} {title}"),
            ))
        return jobs


def _date(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    except ValueError:
        logger.warning("workable: unparsable date %r", value)
        return None
