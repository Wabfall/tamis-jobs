"""Job + verdict -> dict JSON.

Kept apart from `api.py` on purpose: the JSON's shape is the only contract
between the server and the page, and it is tested without starting a
server.
"""
from collections import Counter
from typing import Optional

from src import places
from src.i18n import gettext
from src.models import Job, Verdict


def _day(value) -> Optional[str]:
    """A date, not a timestamp. The page shows days."""
    return value.date().isoformat() if value else None


def board_region(job: Job, zones=()) -> str:
    """The Region filter's value for one offer, in the reader's geography.

    "zone:<place>" when one of the reader's zones covers the offer (the most
    precise, as for the score), "country:<code>" when it lies outside them,
    "remote" when it names no place. It used to be the owner's four classes
    (western France, Île-de-France, rest of France, remote), which filed a
    Madrid offer under "rest of France" for everyone.
    """
    place = places.job_place(job)
    if place is None:
        return "remote"
    covering = [z for z in zones or () if places.covers(z, place)]
    if covering:
        zone = min(covering, key=lambda z: (places.area(z), bool(z.get("excluded")),
                                            -(z.get("bonus") or 0)))
        return "zone:" + zone["place"]
    return "country:" + place.country.lower()


def region_menu(keys, zones=(), language: Optional[str] = None) -> list[dict]:
    """The options of the Region filter: those that hold at least one offer.

    The reader's zones first, in their order, then the countries outside them
    (most offers first), then the offers naming no place. A country where the
    reader has a zone reads "France, outside your zones", so that "France"
    alone does not look like it holds every French offer.
    """
    counts = Counter(keys)
    menu: list[dict] = []
    zone_countries = set()
    for zone in zones or ():
        place = places.PLACES.get(zone["place"])
        if place is None:
            continue
        zone_countries.add(place.country.lower())
        key = "zone:" + zone["place"]
        if counts.get(key) and all(m["value"] != key for m in menu):
            label = place.display(language)
            if zone.get("radius_km"):
                label = gettext(language, "{place} + {km} km",
                                place=label, km=zone["radius_km"])
            menu.append({"value": key, "label": label, "count": counts[key]})
    countries = sorted((k for k in counts if k.startswith("country:")),
                       key=lambda k: (-counts[k], k))
    for key in countries:
        code = key.split(":", 1)[1]
        name = places.country_name(code.upper(), language)
        label = (gettext(language, "{country}, outside your zones", country=name)
                 if code in zone_countries else name)
        menu.append({"value": key, "label": label, "count": counts[key]})
    if counts.get("remote"):
        menu.append({"value": "remote", "label": gettext(language, "No place given"),
                     "count": counts["remote"]})
    return menu


def board_row(job: Job, verdict: Verdict, status: Optional[str],
              zones=()) -> dict:
    """A list row: everything shown without opening the offer.

    No summary, no reservations, no missing skills: at 1340 rows they would
    triple the response for text the list does not show. The verdict's
    sentence is in it: the page must be able to show it without opening the
    offer to know it exists.

    `vote` stays in the payload next to `rating`: verdicts given before the
    scale only have it, were not migrated, and the page shows them for what
    they are.
    """
    return {
        "id": job.id,
        "url": job.url,
        "title": job.title,
        "company": job.company,
        "location": job.location,
        "region": board_region(job, zones),
        "source": job.source,
        "contract": job.contract,
        "tier": job.tier,
        "theme": job.theme,
        "score": job.score,
        "score_growth": job.score_growth,
        "score_passion": job.score_passion,
        "score_stack": job.score_stack,
        "score_money": job.score_money,
        "score_housing": job.score_housing,
        "salary_min": job.salary_min,
        "salary_max": job.salary_max,
        "salary_is_estimated": job.salary_is_estimated,
        "tjm_min": job.tjm_min,
        "tjm_max": job.tjm_max,
        "duration_months": job.duration_months,
        "renewable": job.renewable,
        "work_mode": job.work_mode,
        "remote": job.remote,
        "seniority_fit": job.seniority_fit,
        "posted_at": _day(job.posted_at),
        "first_seen": _day(job.first_seen),
        "last_seen": _day(job.last_seen),
        "alerted": job.alerted,
        "vote": verdict.vote,
        "rating": verdict.rating,
        "reasons": verdict.reasons,
        "comment": verdict.comment,
        "status": status,
    }


def job_detail(job: Job, language: Optional[str] = None) -> dict:
    """What the panel adds to the row, one offer at a time, with the
    summary and risks in the reader's `language`."""
    return {
        "id": job.id,
        "summary": job.summary_in(language),
        "risks": job.risks_in(language),
        "missing_skills": job.missing_skills,
        "description_partial": job.description_partial,
        "language_required": job.language_required,
        "housing_note": job.housing_note,
    }
