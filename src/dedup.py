import hashlib
import re
import unicodedata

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
SOURCE_PRIORITY = {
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


def deduplicate(jobs: list[Job],
                aliases: dict[str, str] | None = None) -> list[Job]:
    """Keep one job per fingerprint, preferring canonical ATS sources."""
    return split_duplicates(jobs, aliases)[0]


def split_duplicates(jobs: list[Job], aliases: dict[str, str] | None = None
                     ) -> tuple[list[Job], list[Job]]:
    """The jobs kept (one per fingerprint, canonical sources first) and the
    others: the same openings on other boards, which the cycle records as
    duplicates so the board can say "seen on 3 sites"."""
    best: dict[str, Job] = {}
    others: list[Job] = []
    for job in jobs:
        fingerprint = content_fingerprint(job)
        incumbent = best.get(fingerprint)
        if incumbent is None:
            best[fingerprint] = job
            continue
        if SOURCE_PRIORITY.get(job.source, 9) < SOURCE_PRIORITY.get(incumbent.source, 9):
            best[fingerprint] = job
            others.append(incumbent)
        else:
            others.append(job)
    kept = _merge_near_twins(list(best.values()), aliases, others)
    return _merge_multi_city(kept), others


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


# --- near twins ---------------------------------------------------------------
#
# The fingerprint wants the same company, the same title and the same city,
# letter for letter once the noise is gone. What readers reported as
# duplicates (2026-12-04) slips through it in three ways: the employer spelled
# differently ("Doctolib" / "Doctolib France SAS"), the title with words moved
# or added ("Engineer, Data" / "Data Engineer - CDI"), the city missing on one
# side. `same_opening` accepts these, and nothing looser: the seniority words
# must agree, and a title that differs by more than word order must come with
# the same ad text.

# Legal forms and country suffixes beyond `_COMPANY_NOISE`, for the near-twin
# test only: changing `content_fingerprint` would orphan every stored one.
_COMPANY_NOISE_WIDE = re.compile(
    r"\b(sas|sasu|sarl|sa|se|ag|kg|gmbh|bv|nv|ltd|limited|inc|llc|ab|oy|as|"
    r"plc|group|groupe|sl|slu|srl|spa|corp|corporation|company|co|holding|"
    r"france|spain|espana|españa|iberia|europe|emea)\b"
)

# Words that say nothing about the job: gender markers split into letters,
# contract and remote mentions, articles.
_TITLE_STOP = frozenset("""
    h f m w d x hf fh mf fm mwd wmd fmx all genders
    cdi cdd permanent freelance remote hybrid hybride teletravail full time
    fulltime temps plein
    de du des la le les l en et and the of a an for pour with avec in at to y
""".split())

# Two titles that differ by one of these are two jobs, however alike the
# rest: a junior and a senior opening of one team share their ad text.
_SENIORITY = frozenset("""
    senior sr junior jr lead staff principal head intern internship stage
    stagiaire alternance alternant apprenti apprentice manager director
    directeur directrice chief vp graduate confirme confirmee expert
""".split())

# A title that is not the same set of words still names the same job when
# most words agree AND the ad says the same thing: the share of 5-word runs of
# the shorter text found in the other.
_TITLE_OVERLAP = 0.6
_TEXT_CONTAINMENT = 0.7
_SHINGLE = 5
_MIN_WORDS = 40


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def company_key(company: str | None, aliases: dict[str, str] | None = None) -> str:
    """The employer, spelled one way: legal forms and country suffixes out,
    then the spelling readers' reports taught (`learned_aliases`)."""
    # Dots out first, so that "S.L." and "S.A." are the words the noise knows.
    folded = _fold(company or "").replace(".", "")
    key = _NON_ALNUM.sub("", _COMPANY_NOISE_WIDE.sub(" ", folded))
    if aliases:
        key = aliases.get(key, key)
    return key


def title_tokens(title: str | None) -> frozenset[str]:
    stripped = _drop_place_segments(_TITLE_NOISE.sub(" ", title or ""))
    words = re.findall(r"[a-z0-9+#]+", _fold(stripped))
    return frozenset(w for w in words if w not in _TITLE_STOP)


def _shingles(text: str | None) -> set[tuple[str, ...]]:
    words = re.findall(r"\w+", _fold(text or ""))
    if len(words) < _MIN_WORDS:
        return set()
    return {tuple(words[i:i + _SHINGLE])
            for i in range(len(words) - _SHINGLE + 1)}


def _places_agree(a: Job, b: Job) -> bool:
    """Two known cities must be the same; a missing one says nothing."""
    city_a, city_b = city_key(a.location), city_key(b.location)
    if city_a and city_b:
        return city_a == city_b
    # The location first: a source's default country (`FR` for a French
    # board) says less than "Spain" written in the ad.
    country_a = infer_country(a.location or "") or a.country
    country_b = infer_country(b.location or "") or b.country
    if country_a and country_b:
        return country_a == country_b
    return True


def same_opening(a: Job, b: Job, aliases: dict[str, str] | None = None) -> bool:
    """Whether two offers are one opening, published twice."""
    key = company_key(a.company, aliases)
    if not key or key != company_key(b.company, aliases):
        return False
    if not _places_agree(a, b):
        return False
    words_a, words_b = title_tokens(a.title), title_tokens(b.title)
    if not words_a or not words_b:
        return False
    if words_a & _SENIORITY != words_b & _SENIORITY:
        return False
    if words_a == words_b:
        return True
    if len(words_a & words_b) / len(words_a | words_b) < _TITLE_OVERLAP:
        return False
    text_a, text_b = _shingles(a.description), _shingles(b.description)
    if not text_a or not text_b:
        return False
    return len(text_a & text_b) / min(len(text_a), len(text_b)) >= _TEXT_CONTAINMENT


def _merge_near_twins(jobs: list[Job], aliases: dict[str, str] | None,
                      dropped: list[Job] | None = None) -> list[Job]:
    """One offer per opening within a cycle, the canonical source kept.

    The offers set aside go to `dropped` when given."""
    groups: dict[str, list[Job]] = {}
    for job in jobs:
        groups.setdefault(company_key(job.company, aliases), []).append(job)
    kept: list[Job] = []
    for key, group in groups.items():
        if not key or len(group) == 1:
            kept.extend(group)
            continue
        survivors: list[Job] = []
        for job in group:
            twin = next((s for s in survivors if same_opening(s, job, aliases)), None)
            if twin is None:
                survivors.append(job)
            elif SOURCE_PRIORITY.get(job.source, 9) < SOURCE_PRIORITY.get(twin.source, 9):
                survivors[survivors.index(twin)] = job
                if dropped is not None:
                    dropped.append(twin)
            elif dropped is not None:
                dropped.append(job)
        kept.extend(survivors)
    return kept


def learned_aliases(pairs: list[tuple[str, str]]) -> dict[str, str]:
    """Employer spellings readers said are one, as {spelling: canonical}.

    `pairs` are (hidden company, kept company) of the duplicate reports.
    Chains resolve to their end ("A" = "B", "B" = "C" gives A and B → C); a
    report contradicting an earlier one cannot loop, it is ignored.
    """
    aliases: dict[str, str] = {}

    def root(key: str) -> str:
        seen = set()
        while key in aliases and key not in seen:
            seen.add(key)
            key = aliases[key]
        return key

    for hidden, kept in pairs:
        a, b = root(company_key(hidden)), root(company_key(kept))
        if a and b and a != b:
            aliases[a] = b
    return {key: root(key) for key in aliases}
