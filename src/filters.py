import re
from datetime import datetime, timezone

from src.config import SearchConfig
from src.esn import is_esn
from src.models import Job

# Languages whose requirement is a deal-breaker. English and French are
# deliberately absent: the historical candidate speaks them (a per-account
# language filter lives in the expectations, `user_prefs`).
_BLOCKING_LANGUAGES = [
    "german", "deutsch", "dutch", "nederlands", "danish", "dansk",
    "swedish", "svenska", "norwegian", "norsk", "finnish", "suomi",
    "italian", "italiano", "portuguese", "português", "polish", "polski",
    "czech", "greek", "spanish", "español", "catalan", "català",
]

# Phrasings marking a firm requirement, as opposed to a mere plus.
_REQUIREMENT_MARKERS = [
    "fluent in {lang}",
    "fluent {lang}",
    "native {lang}",
    "{lang} is required",
    "{lang} required",
    "{lang} is mandatory",
    "must speak {lang}",
    "proficiency in {lang}",
    "{lang} speaker required",
    "muttersprachlich",
]

# Regions that exclude Europe. They often appear in brackets ("Remote (North
# America)"), and _normalise removes them before inferring the country: the job
# then became a mere "remote without a country" and passed.
_NON_EUROPEAN_REGIONS = (
    "north america", "americas", "latam", "latin america", "apac",
    "asia pacific", "us only", "usa only", "united states only",
    "us remote", "canada only",
)


def _foreign_region(location: str) -> str | None:
    low = (location or "").lower()
    for region in _NON_EUROPEAN_REGIONS:
        if region in low:
            return f"region:{region.replace(' ', '_')}"
    return None


_SOFT_MARKERS = ["is a plus", "nice to have", "a bonus", "would be a plus", "not required"]


def _language_block_reason(description: str) -> str | None:
    text = description.lower()

    for lang in _BLOCKING_LANGUAGES:
        for template in _REQUIREMENT_MARKERS:
            phrase = template.replace("{lang}", lang)
            idx = text.find(phrase)
            if idx == -1:
                continue
            # A softened mention in the same sentence cancels the rejection.
            window = text[idx: idx + len(phrase) + 60]
            if any(soft in window for soft in _SOFT_MARKERS):
                continue
            return f"language:{lang}"
    return None


# Generic titles: they say nothing about the job's content. Without a data
# signal next to them, they are off the trajectory, including at an employer
# that attracts him otherwise.
_GENERIC_ROLES = (
    "software engineer", "software developer", "full stack", "fullstack",
    "full-stack", "web developer", "application engineer",
)


def _padded(title: str) -> str:
    """Lowercased title with a space on each side.

    Signals are matched as substrings, so a signal written with a leading
    space — " ml" — is the way config.yml expresses "this token, not a
    fragment of a longer word". Without the padding that signal can never
    match a title that *starts* with the token: "ML Engineer" was silently
    rejected while "MLOps Engineer" passed.
    """
    return f" {title.lower()} "


def _title_in_scope(job: Job, search: SearchConfig) -> bool:
    """Whether the title describes a role on his trajectory.

    The two tracks are not filtered the same way: broad on missions, narrow on
    salaried jobs. A mission is judged on the stack and the subject; a job
    commits a trajectory, so its title must describe an engineering trade.

    Everywhere: an engineering role is required, and a plain "software
    engineer" without any data flavour is refused — including at a music or
    sport employer, where the appeal of the company does not make the role
    itself move him forward.

    The data flavour is required outside the themes listed in
    `engineering_only_themes`. At a music, sport or prestige employer a
    specialised role — computer vision, infrastructure, distributed systems —
    passes without it, because those companies rarely name a role "data
    engineer", and because a year there is the point of the permanent track.
    Measured at Anthropic Paris on 2026-09-09: "Forward Deployed Engineer" and
    "Applied AI Architect" were the only engineering roles in the country and
    neither carried a data word.

    A generic title is still refused everywhere, prestige included: a bare
    "Software Engineer" at a famous employer costs a model call for a role that
    does not move him forward, and there are hundreds of them.
    """
    title = _padded(job.title)

    # On a mission, a data word is enough. A mission is not taken for the
    # trajectory it opens but for what it makes one do for ten months, and the
    # French market names its missions "Data Steward", "Product Owner Data" or
    # "Chef de projet Data" — none of these titles carries an engineering role
    # signal. Measured on 2026-09-13: requiring that signal rejected 37 real
    # data missions out of the 65 rejected by title, while still leaving out
    # what is unwanted (.NET, AMOA, QA).
    if job.contract == "contractor":
        return any(signal in title for signal in search.data_signals)

    strong_role = any(signal in title for signal in search.role_signals)
    weak_role = any(signal in title for signal in search.weak_role_signals)
    if not strong_role and not weak_role:
        return False

    has_data = any(signal in title for signal in search.data_signals)
    if has_data:
        return True
    # A weak role alone does not describe a job: "Tech Lead Data" is one,
    # "Communications Lead" is not. It therefore never grants the engineering
    # exception given to the prestige and passion themes.
    if not strong_role:
        return False
    if any(generic in title for generic in _GENERIC_ROLES):
        return False
    return job.theme in search.engineering_only_themes


def _aware(moment: datetime) -> datetime:
    """Assume UTC for a naive timestamp rather than raising.

    Boards are inconsistent about offsets. Subtracting a naive datetime from
    an aware one raises TypeError, which the collection loop swallows: the
    posting is then never stored, and is re-fetched and re-thrown on every
    cycle, forever, without appearing anywhere in /stats.
    """
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def passes_common_filters(job: Job, search: SearchConfig) -> tuple[bool, str]:
    """What depends on no account: a region outside Europe, a country not found
    for an offer that is not remote, age, required language.

    The pre-LLM gate of the multi-user path (batch 5 of open expectations)
    starts here, then asks each account whether it wants the offer
    (`personal_scoring.annotation_takers`): its countries, its jobs, its
    excluded words, its blocked companies, its zones, its contracts.
    """
    foreign = _foreign_region(job.location)
    if foreign:
        return False, foreign
    if job.country is None and not job.remote:
        return False, "country:unknown"
    return _age_and_language(job, search)


def _age_and_language(job: Job, search: SearchConfig) -> tuple[bool, str]:
    if job.posted_at is not None:
        age_days = (datetime.now(timezone.utc) - _aware(job.posted_at)).days
        if age_days > search.max_age_days:
            return False, f"stale:{age_days}"

    language_reason = _language_block_reason(job.description)
    if language_reason:
        return False, language_reason

    return True, ""


def passes_mandatory_filters(job: Job, search: SearchConfig, *,
                             esn_ok_cdi: bool = False) -> tuple[bool, str]:
    """Returns (passes, reason). reason is an empty string when passes is True.

    `esn_ok_cdi` says at least one active account accepts IT consultancies for
    permanent jobs. It is not a preference: the preference lives in
    `ScoringPrefs` and is judged by `personal_scoring.hard_filter`, account by
    account. It is a billing safeguard, so as not to pay for annotating offers
    nobody wants to see. The caller computes it once per cycle.
    """

    foreign = _foreign_region(job.location)
    if foreign:
        return False, foreign

    if job.country is None:
        if not job.remote:
            return False, "country:unknown"
    elif job.country not in search.countries:
        return False, f"country:{job.country}"

    title = job.title.lower()

    for excluded in search.titles_exclude:
        if re.search(rf"\b{re.escape(excluded)}\b", title):
            return False, f"seniority:{excluded}"

    if not _title_in_scope(job, search):
        return False, "title:out_of_scope"

    company = job.company.lower()
    for blacklisted in search.company_blacklist:
        if blacklisted in company:
            return False, f"company:{blacklisted}"

    # No consultancy for permanent jobs, yes for freelance: a mission is
    # normally found through an intermediary, a salaried job is not. Since the
    # opening to several accounts, the rule is first a preference: it is
    # applied by `personal_scoring.hard_filter`, and is only kept here as long
    # as NOBODY accepts it. The reason is named so that `/reconsider esn` can
    # catch everything up if the rule loosens.
    if not esn_ok_cdi and job.contract != "contractor" and is_esn(
        job.company, job.description, getattr(search, "esn", [])
    ):
        return False, "esn:permanent"

    return _age_and_language(job, search)
