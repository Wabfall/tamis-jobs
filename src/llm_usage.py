# src/llm_usage.py
"""What model calls cost, per user and per month.

Batch 2 creates the counter and shows it; batch 4 uses it to stop a user's
refining at their cap. The signatures are those of the inter-batch contract: do
not change them without it.

Batch 3 of open expectations adds what makes a month's cap: the admin's one-off
top-ups (`budget_credits`) and two operations settings kept in `state` (new
accounts' budget, global cap). The policy — who can still spend, the warnings —
lives in `src.budget`.

The month is the calendar month in UTC. Europe/Paris would shift the boundary
by an hour or two, which has no effect on a budget of a few euros; UTC keeps
the stored dates comparable as text, without conversion.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:          # no import at runtime: users -> database
    from src.users import User

# `annotate`: stage 1, shared (user_id NULL). `refine`: stage 3, batch 4.
# `letter`: application file. `mail`: classification of an email read.
# `prospect`: a web search for prospecting targets (model + web search fees).
PURPOSES = ("annotate", "refine", "letter", "mail", "prospect", "cv")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def month_key(now: datetime | None = None) -> str:
    """"2026-10": the UTC calendar month of `now`, the key of top-ups."""
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m")


def _month_bounds(now: datetime | None) -> tuple[str, str]:
    """The first second of `now`'s month, and the first of the next month."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start.month == 12:
        end = start.replace(year=start.year + 1, month=1)
    else:
        end = start.replace(month=start.month + 1)
    return (start.isoformat(timespec="seconds"),
            end.isoformat(timespec="seconds"))


def record(db, *, user_id: int | None, purpose: str,
           input_tokens: int, output_tokens: int, cost_eur: float) -> None:
    if purpose not in PURPOSES:
        raise ValueError(f"unknown LLM purpose: {purpose!r}")
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO llm_usage (user_id, at, purpose, input_tokens,"
            " output_tokens, cost_eur) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, _now_iso(), purpose, int(input_tokens),
             int(output_tokens), float(cost_eur)),
        )


def calls_since(db, user_id: int, purpose: str, since: datetime) -> int:
    """How many `purpose` calls `user_id` made since `since`: the hourly rate
    `budget.refusal` caps."""
    with db._conn() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM llm_usage WHERE user_id = ? AND purpose = ?"
            " AND at >= ?",
            (user_id, purpose, since.astimezone(timezone.utc)
             .isoformat(timespec="seconds")),
        ).fetchone()[0]


def month_cost(db, user_id: int | None, *, now: datetime | None = None) -> float:
    """The month's total in euros. `None`: the shared rows only."""
    start, end = _month_bounds(now)
    if user_id is None:
        sql = ("SELECT coalesce(sum(cost_eur), 0) FROM llm_usage"
               " WHERE user_id IS NULL AND at >= ? AND at < ?")
        params = (start, end)
    else:
        sql = ("SELECT coalesce(sum(cost_eur), 0) FROM llm_usage"
               " WHERE user_id = ? AND at >= ? AND at < ?")
        params = (user_id, start, end)
    with db._conn() as conn:
        return float(conn.execute(sql, params).fetchone()[0])


def month_total(db, *, now: datetime | None = None) -> float:
    """Everything the month cost, accounts and common pot together."""
    start, end = _month_bounds(now)
    with db._conn() as conn:
        return float(conn.execute(
            "SELECT coalesce(sum(cost_eur), 0) FROM llm_usage"
            " WHERE at >= ? AND at < ?", (start, end)).fetchone()[0])


def recent_months(now: datetime | None = None, count: int = 3) -> list[datetime]:
    """`now`'s month and the `count - 1` previous ones, the most recent first."""
    first = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0)
    months = []
    for _ in range(count):
        months.append(first)
        first = (first.replace(year=first.year - 1, month=12) if first.month == 1
                 else first.replace(month=first.month - 1))
    return months


def by_purpose(db, user_id: int | None, *, now: datetime | None = None) -> dict[str, float]:
    """{purpose: euros} of the month, each purpose present even at zero."""
    start, end = _month_bounds(now)
    owner = "user_id IS NULL" if user_id is None else "user_id = ?"
    params = (start, end) if user_id is None else (user_id, start, end)
    with db._conn() as conn:
        rows = conn.execute(
            f"SELECT purpose, coalesce(sum(cost_eur), 0) FROM llm_usage"
            f" WHERE {owner} AND at >= ? AND at < ? GROUP BY purpose",
            params).fetchall()
    found = {purpose: 0.0 for purpose in PURPOSES}
    found.update({row[0]: float(row[1]) for row in rows})
    return found


def add_credit(db, user_id: int, eur: float, *, created_by: int | None,
               now: datetime | None = None) -> None:
    """A top-up for the current month only: the next month starts again from
    the monthly budget, with nothing to undo."""
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO budget_credits (user_id, month, eur, at, created_by)"
            " VALUES (?, ?, ?, ?, ?)",
            (user_id, month_key(now), float(eur), _now_iso(), created_by))


def month_credits(db, user_id: int, *, now: datetime | None = None) -> float:
    with db._conn() as conn:
        return float(conn.execute(
            "SELECT coalesce(sum(eur), 0) FROM budget_credits"
            " WHERE user_id = ? AND month = ?",
            (user_id, month_key(now))).fetchone()[0])


def month_budget(db, user: "User", *, now: datetime | None = None) -> float:
    """The month's cap: the monthly budget plus the month's top-ups."""
    return user.llm_budget_eur_month + month_credits(db, user.id, now=now)


def budget_remaining(db, user: "User", *, now=None) -> float:
    """The month's cap minus what is already spent. May be negative."""
    return month_budget(db, user, now=now) - month_cost(db, user.id, now=now)


# --- admin settings ----------------------------------------------------------
# In `state` rather than in config.yml: the admin changes them from the page, without redeploying. Missing, they are worth their default.
DEFAULT_BUDGET_KEY = "budget:default_eur_month"
GLOBAL_CAP_KEY = "budget:global_cap_eur_month"
DEFAULT_BUDGET_EUR = 2.0
# A safety net, not a policy: ten times the default budget, far above what
# annotating the whole flow costs today.
DEFAULT_GLOBAL_CAP_EUR = 20.0


def _setting(db, key: str) -> str | None:
    with db._conn() as conn:
        row = conn.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return None if row is None else row[0]


def _put_setting(db, key: str, value: str) -> None:
    with db._conn() as conn:
        conn.execute("INSERT INTO state (key, value) VALUES (?, ?)"
                     " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (key, value))


def default_budget(db) -> float:
    """The monthly budget given to an account when it is created."""
    raw = _setting(db, DEFAULT_BUDGET_KEY)
    return DEFAULT_BUDGET_EUR if raw is None else float(raw)


def set_default_budget(db, eur: float) -> None:
    _put_setting(db, DEFAULT_BUDGET_KEY, repr(float(eur)))


def global_cap(db) -> float | None:
    """The whole installation's monthly cap. None: no cap."""
    raw = _setting(db, GLOBAL_CAP_KEY)
    if raw is None:
        return DEFAULT_GLOBAL_CAP_EUR
    return None if raw == "" else float(raw)


def set_global_cap(db, eur: float | None) -> None:
    _put_setting(db, GLOBAL_CAP_KEY, "" if eur is None else repr(float(eur)))
