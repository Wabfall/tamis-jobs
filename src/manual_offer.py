"""An offer added by hand: a pasted URL becomes a private offer, rated for one.

An application found through one's network, or on a site the collection does
not read, could not be tracked: `applications` points at `jobs`, and only the
collection created jobs. Here, a URL is read (an ATS's API, else the page's
schema.org `JobPosting`, else the page title), shown to the user to check, and
saved as an offer that belongs to them alone (`jobs.added_by`).

Reading a URL chosen by a user from the server is a classic SSRF: every host
is resolved and refused if it is not public, at each redirect, with a short
timeout and a size cap.
"""
import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import socket
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from html import unescape
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import aiohttp

from src import budget
from src.geo import infer_country
from src.models import Job
from src.personal_scoring import (UserScores, apply_annotation,
                                  load_scoring_prefs, refine, score_jobs)
from src.sources.base import clean_html

logger = logging.getLogger(__name__)

SOURCE = "manual"
TIMEOUT_S = 5
MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
USER_AGENT = "Mozilla/5.0 (compatible; job-hunter/1.0)"

# How the draft was obtained, from the most reliable to the least.
FOUND_ATS, FOUND_JSONLD, FOUND_PAGE, FOUND_NONE = "ats", "jsonld", "page", "none"

# Query parameters that only say where a click came from.
_TRACKING = re.compile(r"^(utm_|fbclid$|gclid$|mc_|ref$|refid$|trk)", re.I)


class ManualOfferError(ValueError):
    """A URL that cannot be read. `code` is stable, the message is not."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


@dataclass
class Draft:
    url: str
    title: str = ""
    company: str = ""
    location: str = ""
    description: str = ""
    contract: str = "permanent"
    found: str = FOUND_NONE

    def as_dict(self) -> dict:
        return asdict(self)


# --- URL hygiene ---------------------------------------------------------------

def canonical(url: str) -> str:
    """The URL without its fragment and tracking parameters.

    Raises ManualOfferError("url") for anything but http(s) with a host.
    """
    parts = urlsplit((url or "").strip())
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ManualOfferError("url", "http(s) URL expected")
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                       if not _TRACKING.match(k)])
    netloc = parts.netloc.lower()
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", query, ""))


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


async def ensure_public(host: str, *, resolver=None) -> None:
    """Refuses a host that resolves, even in part, to a non-public address.

    Every address counts: a name answering one public and one private address
    would otherwise let the connection pick the private one.
    """
    resolve = resolver or (lambda h: socket.getaddrinfo(h, None))
    try:
        infos = await asyncio.to_thread(resolve, host)
    except OSError:
        raise ManualOfferError("dns", f"cannot resolve {host}")
    addresses = {info[4][0] for info in infos}
    if not addresses or not all(_public(a) for a in addresses):
        raise ManualOfferError("private", f"{host} is not a public address")


# --- reading -------------------------------------------------------------------

async def _get(session, url: str, *, resolver=None) -> tuple[str, str]:
    """(final URL, body text). Redirects followed by hand, each hop checked."""
    for _ in range(MAX_REDIRECTS + 1):
        await ensure_public(urlsplit(url).hostname, resolver=resolver)
        async with session.get(url, allow_redirects=False,
                               headers={"User-Agent": USER_AGENT}) as response:
            if response.status in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                if not location:
                    raise ManualOfferError("http", "redirect without a target")
                url = canonical(urljoin(url, location))
                continue
            if response.status >= 400:
                raise ManualOfferError("http", f"HTTP {response.status}")
            body = await response.content.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise ManualOfferError("size", "page too large")
            charset = response.charset or "utf-8"
            return url, body.decode(charset, errors="replace")
    raise ManualOfferError("http", "too many redirects")


_GREENHOUSE = re.compile(
    r"^(?:job-)?boards(?:\.eu)?\.greenhouse\.io$", re.I)
_LEVER = re.compile(r"^jobs(?:\.eu)?\.lever\.co$", re.I)


def ats_api(url: str) -> str | None:
    """The API URL of a Greenhouse or Lever offer, or None."""
    parts = urlsplit(url)
    segments = [s for s in parts.path.split("/") if s]
    host = parts.hostname or ""
    if _GREENHOUSE.match(host) and len(segments) >= 3 and segments[1] == "jobs":
        return (f"https://boards-api.greenhouse.io/v1/boards/{segments[0]}"
                f"/jobs/{segments[2]}")
    if _LEVER.match(host) and len(segments) >= 2:
        region = ".eu" if ".eu." in host else ""
        return f"https://api{region}.lever.co/v0/postings/{segments[0]}/{segments[1]}"
    return None


def _from_ats(url: str, api: str, payload: dict) -> Draft:
    slug = [s for s in urlsplit(url).path.split("/") if s][0]
    if "greenhouse" in api:
        return Draft(
            url=url, title=payload.get("title") or "",
            company=payload.get("company_name") or slug.replace("-", " ").title(),
            location=(payload.get("location") or {}).get("name") or "",
            description=clean_html(payload.get("content")), found=FOUND_ATS)
    categories = payload.get("categories") or {}
    commitment = (categories.get("commitment") or "").lower()
    return Draft(
        url=url, title=payload.get("text") or "",
        company=slug.replace("-", " ").title(),
        location=categories.get("location") or "",
        description=payload.get("descriptionPlain") or clean_html(payload.get("description")),
        contract="contractor" if any(w in commitment for w in ("contract", "freelance"))
        else "permanent",
        found=FOUND_ATS)


_LD_BLOCK = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.I | re.S)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_OG = re.compile(r'<meta[^>]+property=["\']og:(title|description|site_name)["\']'
                 r'[^>]+content=["\']([^"\']*)["\']', re.I)


def _postings(node):
    """Every JobPosting in a JSON-LD tree (lists and @graph included)."""
    if isinstance(node, list):
        for item in node:
            yield from _postings(item)
    elif isinstance(node, dict):
        kind = node.get("@type")
        kinds = kind if isinstance(kind, list) else [kind]
        if "JobPosting" in kinds:
            yield node
        if "@graph" in node:
            yield from _postings(node["@graph"])


def _location(posting: dict) -> str:
    places = posting.get("jobLocation") or []
    if isinstance(places, dict):
        places = [places]
    names = []
    for place in places:
        address = (place or {}).get("address") or {}
        if isinstance(address, str):
            names.append(address)
            continue
        city = address.get("addressLocality") or ""
        country = address.get("addressCountry") or ""
        if isinstance(country, dict):
            country = country.get("name") or ""
        names.append(", ".join(p for p in (city, country) if p))
    if posting.get("jobLocationType") == "TELECOMMUTE" and not any(names):
        names.append("Remote")
    return " / ".join(n for n in names if n)


def parse_page(url: str, html: str) -> Draft:
    """The best draft a page gives: its JobPosting, else its titles."""
    for block in _LD_BLOCK.findall(html):
        try:
            data = json.loads(unescape(block.strip()))
        except ValueError:
            continue
        for posting in _postings(data):
            org = posting.get("hiringOrganization") or {}
            kinds = posting.get("employmentType") or ""
            kinds = " ".join(kinds) if isinstance(kinds, list) else str(kinds)
            return Draft(
                url=url, title=unescape(str(posting.get("title") or "")).strip(),
                company=unescape(str(org.get("name") if isinstance(org, dict) else org or "")).strip(),
                location=_location(posting),
                description=clean_html(posting.get("description")),
                contract="contractor" if "CONTRACTOR" in kinds.upper() else "permanent",
                found=FOUND_JSONLD)
    og = {k.lower(): unescape(v).strip() for k, v in _OG.findall(html)}
    title = og.get("title") or ""
    if not title:
        match = _TITLE.search(html)
        title = " ".join(unescape(match.group(1)).split()) if match else ""
    if not title:
        return Draft(url=url)
    return Draft(url=url, title=title, company=og.get("site_name", ""),
                 description=og.get("description", ""), found=FOUND_PAGE)


async def read_url(url: str, *, session=None, resolver=None) -> Draft:
    """A draft of the offer at `url`. Never saves anything.

    A page that cannot be read is not an error for the user: the draft comes
    back empty (`found = "none"`) and the form asks for the fields. Only a URL
    that must not be read at all (not http, private address) raises.
    """
    url = canonical(url)
    await ensure_public(urlsplit(url).hostname, resolver=resolver)
    own = session is None
    if own:
        session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=TIMEOUT_S))
    try:
        api = ats_api(url)
        if api:
            try:
                _, body = await _get(session, api, resolver=resolver)
                return _from_ats(url, api, json.loads(body))
            except (ManualOfferError, ValueError, aiohttp.ClientError,
                    asyncio.TimeoutError) as e:
                logger.info("manual offer: ATS API unreadable for %s: %s", url, e)
        try:
            final, body = await _get(session, url, resolver=resolver)
        except ManualOfferError as e:
            if e.code == "private":
                raise
            logger.info("manual offer: %s unreadable: %s", url, e)
            return Draft(url=url)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            logger.info("manual offer: %s unreadable: %s", url, e)
            return Draft(url=url)
        draft = parse_page(url, body)
        return draft
    finally:
        if own:
            await session.close()


# --- saving --------------------------------------------------------------------

MAX_FIELD = {"title": 300, "company": 200, "location": 200, "description": 30_000}


def clean_fields(body: dict) -> dict:
    """The form's fields, trimmed and bounded. Title and company required."""
    out = {}
    for name, limit in MAX_FIELD.items():
        value = body.get(name, "")
        if not isinstance(value, str):
            raise ManualOfferError("field", f"{name}: text expected")
        out[name] = value.strip()[:limit]
    if not out["title"] or not out["company"]:
        raise ManualOfferError("field", "title and company are required")
    contract = body.get("contract", "permanent")
    out["contract"] = "contractor" if contract == "contractor" else "permanent"
    return out


def existing_id(db, url: str, user_id: int) -> str | None:
    """An offer already known under this URL, if this user may see it."""
    with db._conn() as conn:
        row = conn.execute(
            """SELECT id FROM jobs WHERE url = ?
                 AND (added_by IS NULL OR added_by = ?)
               ORDER BY added_by IS NULL DESC, first_seen LIMIT 1""",
            (url, user_id)).fetchone()
    return row["id"] if row else None


async def add(db, llm, user, url: str, fields: dict, *, finance, search) -> tuple[str, bool]:
    """Saves the offer for `user`, annotates and rates it. (job id, created).

    An offer already known under the same URL, or with the same content
    (`find_twin`), is reused: it is the same job, and a second row would split
    its history. Otherwise a new `manual` offer is born, visible to its author
    alone. The annotation is paid by its author like any file they ask for;
    without budget, the offer keeps a local pre-score.
    """
    url = canonical(url)
    known = existing_id(db, url, user.id)
    if known:
        return known, False

    job = Job(source=SOURCE, url=url, title=fields["title"],
              company=fields["company"], location=fields["location"],
              country=infer_country(fields["location"]),
              description=fields["description"], posted_at=None,
              contract=fields["contract"])
    # One id per author: the same URL pasted by two accounts makes two
    # private offers, never one shared row that only the first could see.
    job.id = hashlib.sha256(f"{SOURCE}:{user.id}:{url}".encode()).hexdigest()[:16]
    twin = db.find_twin(job)
    if twin and existing_id(db, db.get_by_id(twin).url, user.id) == twin:
        return twin, False

    if fields["description"] and llm is not None and budget.can_spend(db, user):
        try:
            annotation, usage = await llm.annotate_job(job)
            budget.charge_annotation(db, usage, [user])
            if annotation is not None:
                apply_annotation(job, annotation, finance,
                                 esn_names=getattr(search, "esn", []))
        except Exception:
            logger.exception("manual offer: annotation failed for %s", url)
    job.first_seen = job.last_seen = datetime.now(timezone.utc)
    db.save(job, filter_reason=None)
    with db._conn() as conn:
        conn.execute("UPDATE jobs SET added_by = ? WHERE id = ?", (user.id, job.id))

    sp = load_scoring_prefs(db, user.id)
    score_jobs(db, user.id, sp, finance, [job], new=False)
    # The offer is this account's alone: its shared score may as well be
    # theirs, which the single-user board reads.
    UserScores(db).mirror_to_jobs(user.id, [job.id])
    if llm is not None:
        try:
            await refine([job], user, sp, llm, db)
        except Exception:
            logger.exception("manual offer: refining failed for %s", url)
    logger.info("manual offer %s added by account %s", job.id, user.id)
    return job.id, True
