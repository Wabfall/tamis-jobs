import logging
from datetime import datetime, timezone

from src.geo import infer_country, normalise_country
from src.models import Job
from src.sources.base import BaseSource, looks_remote

logger = logging.getLogger(__name__)


class LeverSource(BaseSource):
    access_tier = "official"

    def __init__(self, board: str, theme: str, host: str = ""):
        self.board = board
        self.theme = theme
        # Lever runs a separate EU instance (api.eu.lever.co): Kaiko's board
        # only exists there. Default: the global API.
        self.host = host or "api.lever.co"
        self.name = f"lever:{board}"

    async def fetch(self) -> list[Job]:
        url = f"https://{self.host}/v0/postings/{self.board}?mode=json"
        try:
            payload = await self._get_json(url)
        except RuntimeError as e:
            raise RuntimeError(f"lever board '{self.board}': {e}") from e
        return self._parse(payload)

    def _parse(self, payload: list) -> list[Job]:
        jobs: list[Job] = []
        for entry in payload or []:
            categories = entry.get("categories") or {}
            location = categories.get("location") or ""
            country = normalise_country(entry.get("country")) or infer_country(location)

            jobs.append(
                Job(
                    source="lever",
                    url=entry.get("hostedUrl", ""),
                    title=(entry.get("text") or "").strip(),
                    company=self.board.capitalize(),
                    location=location,
                    country=country,
                    description=entry.get("descriptionPlain") or "",
                    posted_at=_from_epoch_ms(entry.get("createdAt")),
                    theme=self.theme,
                    board=self.board,
                    remote=(entry.get("workplaceType") == "remote")
                    or looks_remote(location),
                )
            )
        return jobs


def _from_epoch_ms(value) -> datetime | None:
    if not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        logger.warning("lever: unusable timestamp %r", value)
        return None
