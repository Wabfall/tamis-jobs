import hashlib
import re

from src.geo import city_key, infer_country, is_known_city
from src.models import Job

# Legal suffixes and ad mentions that vary from one source to another for one
# and the same offer.
_COMPANY_NOISE = re.compile(
    r"\b(sas|sarl|sa|gmbh|bv|nv|ltd|limited|inc|llc|ab|oy|as|plc|group)\b"
)
_TITLE_NOISE = re.compile(r"\((?:f/h|h/f|m/f|m/w/d|w/m/d|f/m/x|all genders)\)", re.I)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")

# From this number of cities on, the same title at the same employer is no
# longer a series of distinct offers but a single job open everywhere. Two
# cities stay separate: it is a real location choice, and the disposable income
# can differ a lot from one to the other.
_MULTI_CITY_THRESHOLD = 3

# ATS sources are canonical: full description, direct link, no noise.
_SOURCE_PRIORITY = {
    "greenhouse": 0, "ashby": 0, "lever": 0, "smartrecruiters": 0,
    "rss": 1,
    "jobspy": 2,
}


def _normalise(text: str, noise: re.Pattern) -> str:
    lowered = text.lower()
    lowered = noise.sub(" ", lowered)
    return _NON_ALNUM.sub("", lowered)


def content_fingerprint(job: Job) -> str:
    """Identity of an opening, independent of which board published it."""
    title = _normalise(_TITLE_NOISE.sub(" ", job.title), _NON_ALNUM)
    company = _normalise(job.company, _COMPANY_NOISE)
    city = city_key(job.location) or (job.country or "")
    raw = f"{company}|{title}|{_NON_ALNUM.sub('', city.lower())}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def deduplicate(jobs: list[Job]) -> list[Job]:
    """Keep one job per fingerprint, preferring canonical ATS sources."""
    best: dict[str, Job] = {}
    for job in jobs:
        fingerprint = content_fingerprint(job)
        incumbent = best.get(fingerprint)
        if incumbent is None:
            best[fingerprint] = job
            continue
        if _SOURCE_PRIORITY.get(job.source, 9) < _SOURCE_PRIORITY.get(incumbent.source, 9):
            best[fingerprint] = job
    return _merge_multi_city(list(best.values()))


def _is_place(segment: str) -> bool:
    """Whether a title segment names a country or a city rather than the role."""
    segment = segment.strip()
    if not segment:
        return False
    return infer_country(segment) is not None or is_known_city(city_key(segment))


def _drop_place_segments(title: str) -> str:
    """Remove location segments appended to a job title.

    Ashby boards commonly advertise one role once per country, encoding the
    country in the title: "Forward Deployed Engineer - Software Engineer -
    Spain". Left in, every country looks like a different role.
    """
    segments = re.split(r"\s+[-–—]\s+|,", title)
    kept = [s for s in segments if not _is_place(s)]
    return " ".join(kept) if kept else title


def _role_key(job: Job) -> str:
    """Identity of a role, ignoring where it is offered."""
    stripped = _drop_place_segments(_TITLE_NOISE.sub(" ", job.title))
    title = _normalise(stripped, _NON_ALNUM)
    company = _normalise(job.company, _COMPANY_NOISE)
    return f"{company}|{title}"


def _merge_multi_city(jobs: list[Job]) -> list[Job]:
    """Collapse one role opened in many cities into a single opportunity.

    Keeps a posting located in a city the project has cost-of-living data for,
    so the disposable-income estimate stays computable; the other cities are
    recorded on `also_in` rather than discarded.
    """
    groups: dict[str, list[Job]] = {}
    for job in jobs:
        groups.setdefault(_role_key(job), []).append(job)

    merged: list[Job] = []
    for group in groups.values():
        if len(group) < _MULTI_CITY_THRESHOLD:
            merged.extend(group)
            continue

        ordered = sorted(
            group,
            key=lambda j: (not is_known_city(city_key(j.location)), j.location),
        )
        keeper, others = ordered[0], ordered[1:]
        keeper.also_in = [j.location for j in others if j.location]
        merged.append(keeper)

    return merged
