"""On site, hybrid or remote — what the offer imposes day to day.

A 100 % on-site job is a real minus: he would turn it down for that alone. The
score knew nothing of it. `remote` was a boolean, and Welcome to the Jungle
like Free-Work filed partial remote work under it: a Paris hybrid job was
therefore costed at Barcelona's rent, like real remote, and an on-site job was
told apart from nothing.

Three values, and None when the ad says nothing — the most common case on
LinkedIn. An unknown is not "on site": it costs nothing. The patterns below are
French and English, as the ads are.
"""

import re

REMOTE = "remote"
HYBRID = "hybrid"
ONSITE = "onsite"

# Structured values of the sources, measured on 2026-09-15.
WTTJ_MODES = {"full": REMOTE, "partial": HYBRID, "punctual": HYBRID, "no": ONSITE}
FREEWORK_MODES = {"full": REMOTE, "partial": HYBRID, "none": ONSITE}

# Order matters: "pas de teletravail" contains "teletravail".
_ONSITE = re.compile(
    r"100 ?% (sur site|en pr[ée]sentiel|pr[ée]sentiel|on[- ]?site)"
    r"|(pas|aucun) de t[ée]l[ée]travail|sans t[ée]l[ée]travail"
    r"|t[ée]l[ée]travail (non (possible|autoris[ée])|impossible)"
    r"|full(y)? on[- ]?site|on[- ]?site only|no remote"
    r"|5 ?(jours|j) ?(/ ?5 )?sur site",
    re.IGNORECASE,
)
_REMOTE = re.compile(
    r"full[- ]?remote|100 ?% (remote|t[ée]l[ée]travail)|fully remote"
    r"|remote[- ]first",
    re.IGNORECASE,
)
_HYBRID = re.compile(
    r"t[ée]l[ée]travail|hybrid|hybride|remote partiel|partial remote"
    r"|\d ?(jours?|j) (de |en )?remote|flexible working|work from home",
    re.IGNORECASE,
)


def detect_work_mode(job) -> str | None:
    """The work mode: the source's field first, the text next."""
    declared = getattr(job, "work_mode", None)
    if declared:
        return declared
    text = job.description or ""
    if _ONSITE.search(text):
        return ONSITE
    if job.remote or _REMOTE.search(text):
        return REMOTE
    if _HYBRID.search(text):
        return HYBRID
    return None


# English msgids: the notifier translates them for the reader.
LABELS = {REMOTE: "🌍 remote", HYBRID: "🏠 hybrid", ONSITE: "🏢 on site"}
