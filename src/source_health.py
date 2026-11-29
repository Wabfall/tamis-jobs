"""Report a source failure once, not four times a day.

Every exception of a source went to Telegram, on every six-hour cycle. Measured
on 2026-09-15: `greenhouse:nativeinstruments` had answered 404 since the
company left Greenhouse, and the bot announced it four times a day, endlessly —
a message that says nothing any more from being repeated, and drowns those that
matter.

Tracking is therefore a state, not a stream:
- a failure is only reported when it crosses a threshold of consecutive
  cycles, once, then the recovery is reported once;
- a board answering 404 or 410 does not have a passing problem: it was
  deleted. It is set aside and only tested again once a day, which is enough
  to reinstate it on its own if it comes back;
- the state lives in the `state` table: `_HEALTH` is in memory, and a
  redeployment reset the counters — so notified everything again.
"""

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

_STATE_KEY = "source_health"

# Three cycles, i.e. eighteen hours: enough for an isolated 404 — a board under
# maintenance, an ATS deployment — not to bury a source.
DEAD_AFTER = 3
# An ordinary failure (timeout, 5xx, 429) almost always clears on its own. Two
# days of failures in a row, though, say an API has changed.
FAILING_AFTER = 8
PROBE_EVERY = timedelta(hours=24)

_GONE = re.compile(r"\bHTTP (404|410)\b")
# Workday answers 422 to a wrong tenant/site triple: it is its 404.
_WORKDAY_GONE = re.compile(r"\bHTTP 422\b")

DEAD = "dead"
FAILING = "failing"
RECOVERED = "recovered"


def is_gone(name: str, error: str) -> bool:
    """True when the error says the board no longer exists, not that it
    hiccups."""
    if _GONE.search(error or ""):
        return True
    return name.startswith("workday:") and bool(_WORKDAY_GONE.search(error or ""))


@dataclass
class _Entry:
    failures: int = 0
    notified: bool = False
    dead: bool = False
    last_error: str = ""
    last_attempt: str = ""


class SourceHealth:
    """Failure counters per source, read and written in the `state` table."""

    def __init__(self, db):
        self._db = db
        try:
            raw = json.loads(db.get_state(_STATE_KEY, "{}") or "{}")
        except ValueError:
            raw = {}
        self._entries = {
            name: _Entry(**{k: v for k, v in values.items()
                            if k in _Entry.__dataclass_fields__})
            for name, values in raw.items()
        }

    def save(self):
        self._db.set_state(
            _STATE_KEY,
            json.dumps({name: asdict(e) for name, e in self._entries.items()}),
        )

    def should_fetch(self, name: str, now: datetime) -> bool:
        """A dead board is only queried once a day."""
        entry = self._entries.get(name)
        if entry is None or not entry.dead or not entry.last_attempt:
            return True
        return now - datetime.fromisoformat(entry.last_attempt) >= PROBE_EVERY

    def entry(self, name: str) -> "_Entry | None":
        """The failure counter of a source, None when it has none (read by
        the admin page, `source_monitor`)."""
        return self._entries.get(name)

    def is_dead(self, name: str) -> bool:
        entry = self._entries.get(name)
        return bool(entry and entry.dead)

    def success(self, name: str) -> str | None:
        """Resets the counter to zero; RECOVERED if a failure had been
        announced."""
        entry = self._entries.pop(name, None)
        if entry and entry.notified:
            return RECOVERED
        return None

    def failure(self, name: str, error: str, now: datetime) -> str | None:
        """Counts a failure; returns DEAD or FAILING only on the cycle the
        threshold is crossed."""
        entry = self._entries.setdefault(name, _Entry())
        entry.failures += 1
        entry.last_error = error
        entry.last_attempt = now.isoformat()
        if entry.notified:
            return None

        gone = is_gone(name, error)
        if gone and entry.failures >= DEAD_AFTER:
            entry.dead = True
            entry.notified = True
            return DEAD
        if entry.failures >= FAILING_AFTER:
            entry.notified = True
            return FAILING
        return None
