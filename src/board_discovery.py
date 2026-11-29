"""Find where a dead board went, instead of only burying it.

A company leaving Greenhouse most often goes to a neighbouring ATS, under the
same name. Testing the four families addressable by a mere slug costs four to
twelve requests, once, when the board is declared dead — and turns "it no
longer works" into "here is the line to put in config.yml".

The bot does not fix config.yml itself: the file is mounted read-only, and the
next deployment would overwrite any fix made on the VPS. It proposes; the
repository stays the reference.
"""

import logging
import re
from dataclasses import dataclass
from typing import Awaitable, Callable

import aiohttp

from src.sources.base import USER_AGENT

logger = logging.getLogger(__name__)

# Families queryable by a slug alone. Workday, Eightfold, Phenom and
# SuccessFactors require a host or a triple no name allows guessing — Airbus
# answers on `ag`, not on `airbus`.
_PROBES = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}",
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{slug}/postings",
}

Fetch = Callable[[str], Awaitable[object | None]]


@dataclass(frozen=True)
class Alternative:
    ats: str
    slug: str
    postings: int

    def config_line(self) -> str:
        return f"{{ats: {self.ats}, board: {self.slug}}}"


def slug_variants(slug: str, names: list[str]) -> list[str]:
    """The slug as is, then the usual forms of known company names."""
    variants: list[str] = []

    def _add(value: str):
        if value and value not in variants:
            variants.append(value)

    _add(slug)
    _add(slug.lower())
    for name in names:
        words = re.findall(r"[A-Za-z0-9]+", name or "")
        if not words:
            continue
        _add("".join(words).lower())
        _add("-".join(words).lower())
        _add("".join(w.capitalize() for w in words))
    return variants


def _count(ats: str, payload) -> int:
    """Number of offers in a response, 0 when the board is empty or unknown.

    SmartRecruiters answers 200 with `totalFound: 0` for a company that does
    not exist: the number decides, never the HTTP code.
    """
    if payload is None:
        return 0
    if ats == "lever":
        return len(payload) if isinstance(payload, list) else 0
    if not isinstance(payload, dict):
        return 0
    if ats == "smartrecruiters":
        return int(payload.get("totalFound") or 0)
    return len(payload.get("jobs") or [])


async def _http_fetch(url: str):
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=15)
        ) as session:
            async with session.get(url, headers=headers) as response:
                if response.status != 200:
                    return None
                return await response.json(content_type=None)
    except Exception as e:
        logger.info("probe %s: %s", url, e)
        return None


async def find_alternatives(dead_source: str, names: list[str],
                            fetch: Fetch = _http_fetch) -> list[Alternative]:
    """The boards answering with offers, except the one that just died.

    `dead_source` is the source's name, `ats:slug`. Returns an empty list for a
    family not addressable by slug: better to propose nothing than to propose
    at random.
    """
    dead_ats, _, slug = dead_source.partition(":")
    if not slug:
        return []
    found: list[Alternative] = []
    # Slugs are case-insensitive at most ATSs: without this guard, `splice` and
    # `Splice` returned the same board twice.
    seen: set[tuple[str, str]] = set()
    for variant in slug_variants(slug, names):
        for ats, template in _PROBES.items():
            key = (ats, variant.lower())
            if key in seen or (ats == dead_ats and variant.lower() == slug.lower()):
                continue
            seen.add(key)
            payload = await fetch(template.format(slug=variant))
            postings = _count(ats, payload)
            if postings:
                found.append(Alternative(ats, variant, postings))
    return found
