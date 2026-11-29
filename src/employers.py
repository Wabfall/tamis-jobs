"""Find an employer's CV rating by its name, wherever the offer comes from.

The rating was stamped by the source: only an ATS board of `companies` carried
it. Measured on 2026-09-15: 1064 kept offers out of 1095 came from LinkedIn,
Indeed, Welcome to the Jungle or Free-Work, and all were rated "C". Deezer,
L'Equipe, Apple — or Believe when it came through WTTJ rather than its
SmartRecruiters board — therefore got no bonus, while the permanent track is
precisely where the employer's name counts.

Two indexes:
- the boards of `companies` and the `html_sites`, whose joined slug
  ("backmarket", "saintgobain") is compared with the company's name once its
  words are joined;
- `employers`, for the names that count and have no queryable board. Those
  are compared word by word, as a prefix: "beIN SPORTS France" and
  "Decathlon Technology" find "beIN Sports" and "Decathlon".
"""

import re
import unicodedata
from dataclasses import dataclass, field

_TIER_RANK = {"S": 3, "A": 2, "B": 1, "C": 0}

# Words that dress a name without distinguishing it. "France" is one of them: a
# French subsidiary carries its group's rating.
_NOISE = {
    "group", "groupe", "sa", "sas", "sasu", "se", "inc", "ltd", "llc", "gmbh",
    "ag", "co", "kgaa", "the", "france", "corp", "corporation", "company",
    "holding", "l", "le", "la", "les",
}

# Sources whose rating comes from a config.yml entry: it is authoritative.
_CONFIGURED_SOURCES = (
    "greenhouse", "ashby", "lever", "smartrecruiters", "workday", "eightfold",
    "phenom", "successfactors", "html",
)


def tokens(name: str) -> list[str]:
    """The meaningful words of a name: lowercase, without accents, without
    dressing.

    Public because `src/mail/match.py` compares company names coming from an
    email with the database's, and must do it exactly as here.
    """
    folded = unicodedata.normalize("NFKD", name or "")
    folded = "".join(c for c in folded if not unicodedata.combining(c)).lower()
    return [w for w in re.findall(r"[a-z0-9]+", folded) if w not in _NOISE]


@dataclass
class EmployerTiers:
    by_slug: dict[str, str] = field(default_factory=dict)
    by_name: list[tuple[list[str], str]] = field(default_factory=list)

    @classmethod
    def from_config(cls, config) -> "EmployerTiers":
        index = cls()
        for company in getattr(config, "companies", []):
            index._add_slug(company.board, company.tier)
            for name in getattr(company, "names", []) or []:
                index._add_name(name, company.tier)
        for site in getattr(config, "html_sites", []):
            index._add_name(site.company, site.tier)
        for employer in getattr(config, "employers", []):
            for name in [employer.name, *employer.aliases]:
                index._add_name(name, employer.tier)
        return index

    def _add_slug(self, slug: str, tier: str):
        key = "".join(tokens(slug))
        if key:
            self.by_slug[key] = _best(self.by_slug.get(key), tier)

    def _add_name(self, name: str, tier: str):
        words = tokens(name)
        if words:
            self.by_name.append((words, (tier or "C").upper()))

    def resolve(self, company: str) -> str | None:
        """The best known rating for this name, None if it is nowhere."""
        words = tokens(company)
        if not words:
            return None
        found = self.by_slug.get("".join(words))
        for key, tier in self.by_name:
            if words[:len(key)] == key:
                found = _best(found, tier)
        return found

    def tier_for(self, job) -> str:
        """The rating to apply to an offer.

        An offer coming from a configured board keeps its line's rating. The
        others find it by name, and stay "C" failing that.
        """
        source = (job.source or "").split(":")[0]
        if source in _CONFIGURED_SOURCES and (job.tier or "C").upper() != "C":
            return job.tier.upper()
        return self.resolve(job.company) or (job.tier or "C").upper()


def _best(current: str | None, candidate: str) -> str:
    candidate = (candidate or "C").upper()
    if current is None or _TIER_RANK.get(candidate, 0) > _TIER_RANK.get(current, 0):
        return candidate
    return current
