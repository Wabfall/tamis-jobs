"""The commute axis: how far the offer is from where the reader lives.

An estimate from the straight-line distance (no routing service: the
reader's places stay on this server), turned into minutes one way, then a
score against the reader's own maximum and the days on site:

- up to 60 km, by car: 10 minutes to get going, then about a kilometre a
  minute;
- beyond, by train: half an hour to reach and leave the stations, then
  about 120 km an hour.

The score is 100 next door, 70 at the reader's maximum, 0 at twice it; a
hybrid job weighs less than a full week on site (one day already counts
for half), a fully remote one not at all.
"""
from __future__ import annotations

from src import places

CAR_LIMIT_KM = 60
DEFAULT_MAX_MINUTES = 45
FULL_WEEK = 5
# The days on site assumed when the offer only gives its mode.
MODE_DAYS = {"onsite": 5, "hybrid": 2, "remote": 0}


def minutes_for(km: float) -> int:
    """Minutes one way for a straight-line distance."""
    if km <= CAR_LIMIT_KM:
        return round(10 + km * 1.1)
    return round(30 + km / 2)


def minutes(home_id: str | None, job) -> int | None:
    """Minutes one way from the reader's home to the offer, or None when one
    of the two places is unknown or has no coordinates (a region, a
    country, an offer naming no place)."""
    if not home_id:
        return None
    home = places.PLACES.get(home_id)
    there = places.job_place(job)
    if home is None or there is None or None in (home.lat, home.lon, there.lat, there.lon):
        return None
    return minutes_for(places.haversine_km(home.lat, home.lon, there.lat, there.lon))


def days_on_site(job) -> int:
    days = getattr(job, "onsite_days_per_week", None)
    if days is not None:
        return max(0, min(FULL_WEEK, int(days)))
    return MODE_DAYS.get(getattr(job, "work_mode", None) or "", 3)


def score(job, home_id: str | None, max_minutes: int | None) -> int | None:
    """The commute axis, 0-100, or None when it cannot be estimated."""
    days = days_on_site(job)
    if days == 0 and (getattr(job, "work_mode", None) == "remote"):
        return 100
    one_way = minutes(home_id, job)
    if one_way is None:
        return None
    limit = max(1, max_minutes or DEFAULT_MAX_MINUTES)
    if one_way <= limit:
        full = 100 - 30 * one_way / limit
    else:
        full = max(0.0, 70 - 70 * (one_way - limit) / limit)
    # The days on site weigh, but even one day of a long trip counts for
    # half: two days of three hours are still a long week.
    weight = min(1.0, 0.4 + 0.12 * days)
    return round(100 - (100 - full) * weight)
