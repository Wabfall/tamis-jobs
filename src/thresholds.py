"""Thresholds as a rank in one's own scores, rather than as points.

An absolute threshold is tied to the weights: 74 meant something with the
owner's, and nothing with a new account's defaults, which top out at 53 — its
Telegram stayed silent until everything was set. A rank does not care about
the scale: "my best 5 %" means the same with any weights and any profile.

The rank is read on this account's scores of the last `WINDOW_DAYS`, offers
excluded by their hard filter left out. Under `COLD_START` scores there is no
distribution to speak of: the points stay, brought down to what the weights
can reach.
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from src.user_prefs import alert_ceiling, digest_floor
from src.users import user_state_key

WINDOW_DAYS = 30
COLD_START = 50
ALERT_TOP = 0.05      # alert: the best 5 %
DIGEST_TOP = 0.25     # digest: drawn from the best 25 %
REFINE_TOP = 0.25     # fine analysis: the best 25 % of pre-scores
ALERTS_PER_DAY = 3    # relative mode: at most this many alerts a day


@dataclass(frozen=True)
class Effective:
    mode: str           # "absolute", "relative" or "cold" (relative, too few scores)
    alert: int
    digest: int
    refine: int
    sample: int         # scores the rank was read on


def _quantile(values: list[int], top: float) -> int:
    """The score above which lie the best `top` of `values` (sorted copy).

    The value at the boundary is included: "the best 5 %" of 100 scores is
    the 5th best and up, ties included.
    """
    ordered = sorted(values, reverse=True)
    index = max(0, min(len(ordered) - 1, int(len(ordered) * top) - 1))
    return ordered[index]


def _recent(db, user_id: int, column: str, now: datetime) -> list[int]:
    since = (now - timedelta(days=WINDOW_DAYS)).isoformat()
    with db._conn() as conn:
        rows = conn.execute(
            f"""SELECT u.{column} AS v FROM user_job_scores u
                JOIN jobs j ON j.id = u.job_id
                WHERE u.user_id = ? AND u.excluded IS NULL
                  AND u.{column} IS NOT NULL AND j.first_seen >= ?""",
            (user_id, since)).fetchall()
    return [r["v"] for r in rows]


def effective(db, user_id: int, sp, *, now: datetime | None = None) -> Effective:
    """The thresholds that apply to this account right now."""
    if getattr(sp, "threshold_mode", "absolute") != "relative":
        return Effective("absolute", sp.alert_threshold, sp.digest_threshold,
                         getattr(sp, "refine_threshold", sp.digest_threshold), 0)
    now = now or datetime.now(timezone.utc)
    scores = _recent(db, user_id, "score", now)
    if len(scores) < COLD_START:
        alert = min(sp.alert_threshold, alert_ceiling(sp.weights))
        digest = min(sp.digest_threshold, digest_floor(sp.weights), alert)
        return Effective("cold", alert, digest,
                         min(sp.refine_threshold, digest), len(scores))
    alert = _quantile(scores, ALERT_TOP)
    digest = min(_quantile(scores, DIGEST_TOP), alert)
    prescores = _recent(db, user_id, "prescore", now)
    refine = (_quantile(prescores, REFINE_TOP) if len(prescores) >= COLD_START
              else min(sp.refine_threshold, digest))
    return Effective("relative", alert, digest, refine, len(scores))


def _counter_key(user_id: int, day: date) -> str:
    return user_state_key(user_id, f"alerts:{day.isoformat()}")


def alerts_left(db, user_id: int, mode: str, *, today: date | None = None) -> int | None:
    """How many alerts may still go out today; None = no cap (absolute)."""
    if mode == "absolute":
        return None
    day = today or datetime.now(timezone.utc).date()
    sent = int(db.get_state(_counter_key(user_id, day)) or 0)
    return max(0, ALERTS_PER_DAY - sent)


def count_alerts(db, user_id: int, n: int, *, today: date | None = None) -> None:
    if n <= 0:
        return
    day = today or datetime.now(timezone.utc).date()
    key = _counter_key(user_id, day)
    db.set_state(key, str(int(db.get_state(key) or 0) + n))
