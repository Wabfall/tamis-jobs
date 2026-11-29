"""Read a board as often as it brings something.

Every board was read on every six-hour cycle, whatever it gave: a board whose
three offers have not moved in a month cost as many requests as one that
publishes daily. The rhythm follows the yield instead (audit, "this month"):
a board that brings no new offer for a day is read every twelve hours, after
three days every eighteen. One new offer puts it back on every cycle.

Eighteen hours is a ceiling, not a step on the way: an offer not seen for 48
hours is taken as gone (`database._STALE_AFTER_HOURS`), and a board read
every 18 hours can miss one read without its offers expiring.

Only the boards read as they are: the sources the search plan drives already
have their quotas. The state lives in the `state` table, like
`source_health`, so that a redeployment does not reset it.
"""
import json
from datetime import datetime, timedelta

_STATE_KEY = "source_rhythm"

# (consecutive reads without a new offer, interval between two reads)
STEPS = ((12, timedelta(hours=18)), (4, timedelta(hours=12)))


class SourceRhythm:
    def __init__(self, db):
        self._db = db
        try:
            raw = json.loads(db.get_state(_STATE_KEY, "{}") or "{}")
        except ValueError:
            raw = {}
        self._entries = raw if isinstance(raw, dict) else {}

    def interval(self, name: str) -> timedelta | None:
        empty = self._entries.get(name, {}).get("empty", 0)
        for threshold, interval in STEPS:
            if empty >= threshold:
                return interval
        return None

    def should_fetch(self, name: str, now: datetime) -> bool:
        interval = self.interval(name)
        last = self._entries.get(name, {}).get("last_read")
        if interval is None or not last:
            return True
        # Two minutes of slack: cycles start every six hours give or take
        # the previous one's duration, and a board due "in 30 s" must not
        # wait six more hours.
        return now - datetime.fromisoformat(last) >= interval - timedelta(minutes=2)

    def record(self, name: str, new_offers: int, now: datetime) -> None:
        entry = self._entries.setdefault(name, {})
        entry["empty"] = 0 if new_offers else entry.get("empty", 0) + 1
        entry["last_read"] = now.isoformat()

    def save(self) -> None:
        self._db.set_state(_STATE_KEY, json.dumps(self._entries))
