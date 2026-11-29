"""Recognise an IT consultancy, a consulting firm, a recruiter or an
aggregator.

These employers are set aside for permanent jobs and kept for freelance: a
mission is normally found through an intermediary, a salaried job is not.

The filter runs before the model call, so detection only reads the ad's name
and text. It is an advantage: measured on 2026-09-18, the 485 offers set aside
this way no longer cost an LLM call each.
"""

import re
import unicodedata

# Phrasings that betray staffing, whatever the company's name. Deliberately
# narrow: each marker names the subcontracting relationship, never the sector.
# "services" alone would set aside Amazon Web Services and Orange Business
# Services; "conseil" alone would set aside a Conseiller job. The patterns are
# French on purpose: they match French ads.
ESN_MARKERS = [
    r"chez (?:l'un de )?nos clients",
    # "le compte de nos clients" as much as "le compte d'un de nos clients":
    # the first version only accepted the elision and missed the most common
    # form.
    r"pour (?:le compte (?:de |d'))?(?:l'un de )?nos clients",
    r"au sein de nos équipes chez",
    r"\ben régie\b",
    r"\bnotre client\b",
    r"\bsociété de conseil\b",
    r"\bcabinet de conseil\b",
    r"\bESN\b",
    r"\bSSII\b",
    r"\bsociété de services du numérique\b",
    r"\bportage salarial\b",
    r"\bconsulting firm\b",
    r"\bstaffing\b",
]

_MARKER_RE = re.compile("|".join(ESN_MARKERS), re.I)

# Words that dress a name without distinguishing it, as in employers.py.
_NOISE = {"group", "groupe", "sa", "sas", "sasu", "inc", "ltd", "llc", "the",
          "france", "corp", "company", "holding", "technologies", "technology",
          "engineering"}


def _tokens(name: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", name or "")
    folded = "".join(c for c in folded if not unicodedata.combining(c)).lower()
    return [w for w in re.findall(r"[a-z0-9]+", folded) if w not in _NOISE]


def name_is_esn(company: str, names: list[str]) -> bool:
    """True if the name starts with an entry of the list, word for word.

    Compared as a prefix like `employers.resolve`: "CGI France" finds "cgi",
    "Capgemini Engineering SAS" finds "capgemini".
    """
    tokens = _tokens(company)
    if not tokens:
        return False
    for entry in names or []:
        key = _tokens(entry)
        if key and tokens[:len(key)] == key:
            return True
    return False


def text_is_esn(description: str) -> bool:
    """True if the ad describes an engagement at a client's."""
    return bool(_MARKER_RE.search(description or ""))


def is_esn(company: str, description: str, names: list[str]) -> bool:
    return name_is_esn(company, names) or text_is_esn(description)
