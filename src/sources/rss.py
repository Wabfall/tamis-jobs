import logging
from datetime import datetime, timezone

import feedparser

from src.geo import infer_country
from src.models import Job
from src.sources.base import BaseSource, clean_html, looks_remote

logger = logging.getLogger(__name__)


class RSSSource(BaseSource):
    """Generic RSS job feed. Fields are best-effort — feeds vary wildly."""
    access_tier = "official"

    def __init__(self, feed_url: str, theme: str = "data"):
        self.feed_url = feed_url
        self.theme = theme
        self.name = f"rss:{feed_url.split('//')[-1].split('/')[0]}"

    async def fetch(self) -> list[Job]:
        parsed = feedparser.parse(self.feed_url)
        if parsed.bozo and not parsed.entries:
            raise RuntimeError(f"rss feed '{self.feed_url}': {parsed.bozo_exception}")
        return self._parse(parsed.entries)

    def _parse(self, entries) -> list[Job]:
        jobs: list[Job] = []
        for entry in entries:
            title = (entry.get("title") or "").strip()
            summary = clean_html(entry.get("summary") or entry.get("description"))
            location = entry.get("location") or ""

            jobs.append(
                Job(
                    source="rss",
                    url=entry.get("link", ""),
                    title=title,
                    company=entry.get("author") or "",
                    location=location,
                    country=infer_country(location) or infer_country(title),
                    description=summary,
                    posted_at=_from_struct_time(entry.get("published_parsed")),
                    theme=self.theme,
                    remote=looks_remote(f"{location} {title}"),
                )
            )
        return jobs


def _from_struct_time(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime(*value[:6], tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
