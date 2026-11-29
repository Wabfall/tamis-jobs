"""Talentsoft (Cegid) career sites, through the public RSS export.

Air France, Naval Group, Stellantis, Sacem and Matmut publish on Talentsoft.
`/handlers/offerRss.ashx?LCID=1036` lists the most recent offers (20) with a
title prefixed by the offer reference, three categories — job family,
contract, address — and the description. The feed ignores keyword filters:
collected every cycle, it still catches each new posting as it appears.
"""
import html as html_lib
import logging
import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

import aiohttp

from src.geo import infer_country
from src.models import Job
from src.sources.base import USER_AGENT, BaseSource, clean_html, looks_remote

logger = logging.getLogger(__name__)

_REF_PREFIX = re.compile(r"^\s*[\w-]*\d[\w-]*\s+-\s+")


class TalentsoftSource(BaseSource):
    access_tier = "official"

    def __init__(self, host: str, board: str, theme: str):
        self.host = host
        self.board = board
        self.theme = theme
        self.name = f"talentsoft:{board}"

    async def fetch(self) -> list[Job]:
        url = f"https://{self.host}/handlers/offerRss.ashx?LCID=1036"
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            async with session.get(url, headers={"User-Agent": USER_AGENT}) as r:
                if r.status != 200:
                    raise RuntimeError(f"talentsoft '{self.board}': HTTP {r.status}")
                text = await r.text()
        return self._parse(text)

    def _parse(self, text: str) -> list[Job]:
        try:
            root = ET.fromstring(text)
        except ET.ParseError as e:
            raise RuntimeError(f"talentsoft '{self.board}': {e}") from e
        jobs: list[Job] = []
        for item in root.iter("item"):
            title = _REF_PREFIX.sub("", (item.findtext("title") or "").strip())
            categories = [(c.text or "").strip() for c in item.findall("category")]
            contract = next((c for c in categories if _is_contract(c)), "")
            # The address is the last category that is neither the family nor
            # the contract.
            others = [c for c in categories if c and c != contract]
            location = others[-1] if len(others) > 1 else ""
            job = Job(
                source="talentsoft",
                url=html_lib.unescape((item.findtext("link") or "").strip()),
                title=title,
                company=self.board.capitalize(),
                location=location,
                country=infer_country(location) or ("FR" if location else None),
                description=clean_html(item.findtext("description")),
                posted_at=_date(item.findtext("pubDate")),
                theme=self.theme,
                board=self.board,
                remote=looks_remote(f"{location} {title}"),
            )
            if contract:
                # The model reads the contract from the text: say it first.
                job.description = f"Contrat : {contract}. {job.description}"
            jobs.append(job)
        return jobs


_CONTRACT_WORDS = ("cdi", "cdd", "stage", "alternance", "apprentissage", "intérim",
                   "interim", "vie", "v.i.e", "duree indeterminee", "durée indéterminée",
                   "duree determinee", "durée déterminée")


def _is_contract(category: str) -> bool:
    return category.strip().lower() in _CONTRACT_WORDS


def _date(value):
    if not value:
        return None
    try:
        return parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
