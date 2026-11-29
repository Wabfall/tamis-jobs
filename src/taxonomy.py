"""The taxonomy: what the tool knows how to search for.

Read once, from `config/taxonomy.yaml`. Everything else derives from it: the
closed list of families the model can return (`ROLE_FAMILIES`), the sectors
(`SECTORS`), the catalogue of jobs the page offers, the countries and levels
one can target, and the part of the annotation prompt that describes the
families.

The file lives in the repository and in the image: it is not a secret, and
a taxonomy that differed between the code and the container would break the
validation of already stored expectations.

Labels are English, the source language; `options()` returns them as
`lazy` texts for the page to show in the reader's language.
"""
import os
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import yaml

from src.i18n import lazy

_PATH = Path(os.getenv("TAXONOMY_PATH",
                       Path(__file__).resolve().parents[1] / "config" / "taxonomy.yaml"))

# The seven original families, those the stock annotated before 2026-10-09
# carries. Every family added since must name one of them in `legacy`.
ORIGINAL_FAMILIES = ("data_eng", "ops", "gouvernance", "analyse", "science",
                     "produit", "autre")


def fold(text) -> str:
    """Lowercase, no accents, collapsed spaces: the compared form."""
    plain = unicodedata.normalize("NFKD", str(text or ""))
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return " ".join(plain.lower().split())


@dataclass(frozen=True)
class JobKind:
    """A job of the catalogue."""
    id: str
    label: str
    family: str
    search: tuple[str, ...]
    match: tuple[str, ...]


@dataclass(frozen=True)
class Family:
    code: str
    label: str
    domain: str
    annotate: str
    # The original family it breaks away from; itself for the seven.
    legacy: str
    jobs: tuple[JobKind, ...]


class TaxonomyError(ValueError):
    pass


def _load(path: Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise TaxonomyError(f"{path}: YAML object expected")
    return data


def _families(data: dict) -> tuple[Family, ...]:
    out: list[Family] = []
    seen_jobs: set[str] = set()
    for domain, block in (data.get("domains") or {}).items():
        if not block.get("enabled", False):
            continue
        for code, fam in (block.get("families") or {}).items():
            legacy = fam.get("legacy", code)
            if legacy not in ORIGINAL_FAMILIES:
                raise TaxonomyError(
                    f"family {code}: `legacy` must name an original family "
                    f"({', '.join(ORIGINAL_FAMILIES)}), not {legacy!r}")
            jobs = []
            for job in fam.get("jobs") or []:
                if job["id"] in seen_jobs:
                    raise TaxonomyError(f"duplicate job: {job['id']}")
                seen_jobs.add(job["id"])
                jobs.append(JobKind(
                    id=job["id"], label=job["label"], family=code,
                    search=tuple(job.get("search") or ()),
                    match=tuple(fold(m) for m in job.get("match") or ())))
            out.append(Family(code=code, label=fam["label"], domain=domain,
                              annotate=" ".join(str(fam["annotate"]).split()),
                              legacy=legacy, jobs=tuple(jobs)))
    codes = [f.code for f in out]
    if len(set(codes)) != len(codes):
        raise TaxonomyError("duplicate family code")
    missing = [c for c in ORIGINAL_FAMILIES if c not in codes]
    if missing:
        raise TaxonomyError(
            f"original families missing: {missing}. They are in the "
            "annotated stock: none is ever removed.")
    # "autre" always last: it is the fallback value.
    return tuple(sorted(out, key=lambda f: f.code == "autre"))


_DATA = _load(_PATH)
FAMILIES: tuple[Family, ...] = _families(_DATA)
ROLE_FAMILIES: tuple[str, ...] = tuple(f.code for f in FAMILIES)
FAMILY_LABELS: dict[str, str] = {f.code: f.label for f in FAMILIES}
LEGACY: dict[str, str] = {f.code: f.legacy for f in FAMILIES}
JOBS: dict[str, JobKind] = {j.id: j for f in FAMILIES for j in f.jobs}
SECTORS: tuple[str, ...] = tuple(_DATA.get("sectors") or ())
SECTOR_LABELS: dict[str, str] = dict(_DATA.get("sectors") or {})
COUNTRIES: dict[str, dict] = dict(_DATA.get("countries") or {})
LEVELS: dict[str, str] = dict(_DATA.get("levels") or {})

if "autre" not in SECTORS:
    raise TaxonomyError("the sector \"autre\" is the fallback value: it is missing")


def expand_role_penalty(penalty: dict[str, int]) -> dict[str, int]:
    """A per-family scale, completed for the families it does not name.

    An added family takes the penalty of its original family; an empty scale
    stays empty ("no rule"). That is what keeps scores identical when the
    taxonomy grows: a backend job, annotated "autre" yesterday and "backend"
    tomorrow, costs the same.
    """
    if not penalty:
        return {}
    out = dict(penalty)
    for code in ROLE_FAMILIES:
        if code not in out and LEGACY[code] in penalty:
            out[code] = penalty[LEGACY[code]]
    return out


def jobs_for_terms(terms) -> tuple[list[str], list[dict]]:
    """The catalogue jobs carrying these search terms, and the terms left
    without a job, as custom jobs.

    Used to translate the historical terms of `config.yml`
    (`user_prefs.OWNER_SEARCH_TERMS`) into jobs of account no. 1. A term is
    attached to the job one of whose `search` terms has the same folded
    form.
    """
    index = {fold(term): job.id for job in JOBS.values() for term in job.search}
    known: list[str] = []
    custom: list[dict] = []
    for term in terms:
        job_id = index.get(fold(term))
        if job_id:
            if job_id not in known:
                known.append(job_id)
        elif fold(term) not in [fold(c["label"]) for c in custom]:
            custom.append({"label": str(term).strip(),
                           "keywords": [fold(term)], "family": "autre"})
    return known, custom


def annotation_families_text() -> str:
    """The list of families as the annotation prompt gives it."""
    return "\n".join(f'  "{f.code}" : {f.annotate}' for f in FAMILIES)


def annotation_sectors_text() -> str:
    return ", ".join(f'"{s}"' for s in SECTORS)


def options() -> dict:
    """What the expectations page receives to build its choices; labels are
    `lazy`, translated by the API for the reader."""
    return {
        "families": [{"code": f.code, "label": lazy(f.label), "domain": f.domain}
                     for f in FAMILIES],
        # `search` and `match`: the keywords the page shows under a job, so
        # that one knows what will be searched and recognised.
        "jobs": [{"id": j.id, "label": lazy(j.label), "family": j.family,
                  "search": list(j.search), "match": list(j.match)}
                 for j in JOBS.values()],
        "sectors": {code: lazy(label) for code, label in SECTOR_LABELS.items()},
        "countries": {code: dict(country, label=lazy(country["label"]))
                      for code, country in COUNTRIES.items()},
        "levels": {code: lazy(label) for code, label in LEVELS.items()},
    }
