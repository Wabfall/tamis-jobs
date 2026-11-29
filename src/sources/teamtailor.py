"""Teamtailor career sites, through the public RSS feed every one of them serves.

Deezer recruits on Teamtailor (deezer.teamtailor.com), and nothing else the bot
reads carries its postings reliably: LinkedIn blocks often, and the generic
`RSSSource` loses what matters — the feed gives no `author`, and the place sits
in a `tt:locations` extension that feedparser does not expose. An offer without
a company or a place could get neither the employer's bonus nor its zone.
"""
import logging
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

import aiohttp

from src.geo import infer_country
from src.models import Job
from src.sources.base import USER_AGENT, BaseSource, clean_html, looks_remote

logger = logging.getLogger(__name__)

_TT = "{https://teamtailor.com/locations}"


class TeamtailorSource(BaseSource):
    access_tier = "official"

    def __init__(self, board: str, theme: str, host: str = ""):
        self.board = board
        self.theme = theme
        # Many companies serve their Teamtailor site on their own domain
        # (career.spendesk.com, careers.ateme.com): same feed, other host.
        self.host = host or f"{board}.teamtailor.com"
        self.name = f"teamtailor:{board}"

    async def fetch(self) -> list[Job]:
        url = f"https://{self.host}/jobs.rss"
        headers = {"User-Agent": USER_AGENT, "Accept": "application/rss+xml"}
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30)
        ) as session:
            async with session.get(url, headers=headers) as response:
                if response.status != 200:
                    raise RuntimeError(
                        f"teamtailor board '{self.board}': HTTP {response.status}")
                text = await response.text()
        return self._parse(text)

    def _parse(self, text: str) -> list[Job]:
        try:
            root = ET.fromstring(text)
        except ET.ParseError as e:
            raise RuntimeError(f"teamtailor board '{self.board}': {e}") from e
        jobs: list[Job] = []
        for item in root.iter("item"):
            places = item.findall(f"{_TT}locations/{_TT}location")
            first = places[0] if places else None
            city = _text(first, f"{_TT}city")
            country_name = _text(first, f"{_TT}country")
            location = ", ".join(part for part in (city, country_name) if part)
            remote_status = (_text(item, "remoteStatus") or "").lower()
            jobs.append(Job(
                source="teamtailor",
                url=_text(item, "link"),
                title=_text(item, "title"),
                company=self.board.capitalize(),
                location=location,
                country=infer_country(location),
                description=clean_html(_text(item, "description")),
                posted_at=_date(_text(item, "pubDate")),
                theme=self.theme,
                board=self.board,
                remote=remote_status in ("fully", "remote") or looks_remote(location),
            ))
        return jobs


def _text(node, tag: str) -> str:
    if node is None:
        return ""
    found = node.find(tag)
    return (found.text or "").strip() if found is not None and found.text else ""


def _date(value: str):
    if not value:
        return None
    try:
        return parsedate_to_datetime(value)
    except (TypeError, ValueError):
        logger.warning("teamtailor: unparsable date %r", value)
        return None
