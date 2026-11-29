# src/admin_queries.py
"""What the administration page reads, and nothing else.

Read-only, in direct SQL: these queries cross the tables of several batches
(batch 3's preferences, batch 6's mail accounts) without those batches having
to expose a method for the admin. A missing table — a batch not delivered yet —
returns an empty value instead of an error: the admin page must open whatever
the delivery order.

Lists are bounded: the page shows an account, not an export.
"""
import json
import sqlite3
from datetime import datetime

from src import budget, llm_usage

LIMIT = 200


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone() is not None


def linked_mail_user_ids(db) -> set[int]:
    """The accounts with a mailbox being read. Empty as long as batch 6 is
    missing."""
    with db._conn() as conn:
        if not table_exists(conn, "mail_accounts"):
            return set()
        return {row[0] for row in conn.execute("SELECT user_id FROM mail_accounts")}


def usage_months(db, user_id: int | None, *, now: datetime | None = None) -> list[dict]:
    """The last three months, the most recent first: {month, per purpose,
    total}."""
    months = []
    for month in llm_usage.recent_months(now):
        parts = llm_usage.by_purpose(db, user_id, now=month)
        months.append({"month": month.strftime("%Y-%m"),
                       "by_purpose": {k: round(v, 4) for k, v in parts.items()},
                       "total_eur": round(sum(parts.values()), 4)})
    return months


def account_row(db, user, *, mail_linked: bool, now: datetime | None = None) -> dict:
    st = budget.status(db, user, now=now)
    return {
        "id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "is_active": user.is_active,
        "is_admin": user.is_admin,
        # The chat_id itself is not shown: linked or not is enough for the
        # admin.
        "telegram_linked": user.telegram_chat_id is not None,
        "mail_linked": mail_linked,
        "created_at": user.created_at,
        "last_login_at": user.last_login_at,
        "month_cost_eur": round(st.spent_eur, 4),
        "budget_eur_month": user.llm_budget_eur_month,
        # The month's cap: monthly budget + the month's top-ups.
        "credits_eur": round(st.credits_eur, 4),
        "month_budget_eur": round(st.budget_eur, 4),
        "budget_remaining_eur": round(st.remaining_eur, 4),
        "budget_exempt": user.budget_exempt,
        "budget_level": st.level,
        "usage": usage_months(db, user.id, now=now),
    }


def account_rows(db, users, *, now: datetime | None = None) -> list[dict]:
    linked = linked_mail_user_ids(db)
    return [account_row(db, u, mail_linked=u.id in linked, now=now) for u in users]


def _json_list(value) -> list:
    try:
        parsed = json.loads(value) if value else []
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def _preferences(conn, user_id: int) -> tuple[dict | None, str | None]:
    if not table_exists(conn, "user_preferences"):
        return None, None
    row = conn.execute(
        "SELECT data, updated_at FROM user_preferences WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if row is None:
        return None, None
    try:
        data = json.loads(row["data"])
    except (TypeError, ValueError):
        # Show the text rather than nothing: it is precisely the case where the
        # admin needs to see what is in the database.
        data = {"_illisible": row["data"]}
    return data, row["updated_at"]


def _feedback(conn, user_id: int) -> list[dict]:
    rows = conn.execute("""
        SELECT f.job_id, f.vote, f.rating, f.reasons, f.comment, f.created_at,
               j.title, j.company
        FROM feedback f LEFT JOIN jobs j ON j.id = f.job_id
        WHERE f.user_id = ?
        ORDER BY f.created_at DESC LIMIT ?
    """, (user_id, LIMIT)).fetchall()
    return [dict(row, reasons=_json_list(row["reasons"])) for row in rows]


def _applications(conn, user_id: int) -> list[dict]:
    rows = conn.execute("""
        SELECT a.job_id, a.status, a.generated_at, a.status_at,
               j.title, j.company
        FROM applications a LEFT JOIN jobs j ON j.id = a.job_id
        WHERE a.user_id = ?
        ORDER BY coalesce(a.status_at, a.generated_at) DESC LIMIT ?
    """, (user_id, LIMIT)).fetchall()
    return [dict(row) for row in rows]


def _opportunities(conn, user_id: int) -> dict:
    # Both tables are created by `OpportunityWorkspace`, not by `Database`: a
    # database that never served the notebook does not have them.
    notes, events = [], []
    if table_exists(conn, "opportunity_notes"):
        notes = [dict(r) for r in conn.execute("""
            SELECT kind, target_id, criterion, verdict, note, source,
                   observed_on, updated_at
            FROM opportunity_notes WHERE user_id = ?
            ORDER BY updated_at DESC LIMIT ?
        """, (user_id, LIMIT))]
    if table_exists(conn, "opportunity_events"):
        events = [dict(r) for r in conn.execute("""
            SELECT id, kind, target_id, stage, channel, note, occurred_on
            FROM opportunity_events WHERE user_id = ?
            ORDER BY occurred_on DESC, id DESC LIMIT ?
        """, (user_id, LIMIT))]
    return {"notes": notes, "events": events}


def user_detail(db, user, *, now: datetime | None = None) -> dict:
    """Everything the admin consults of an account, read-only."""
    account = account_row(db, user, mail_linked=user.id in linked_mail_user_ids(db),
                          now=now)
    with db._conn() as conn:
        preferences, updated_at = _preferences(conn, user.id)
        return {
            "account": account,
            "preferences": preferences,
            "preferences_updated_at": updated_at,
            "feedback": _feedback(conn, user.id),
            "applications": _applications(conn, user.id),
            "opportunities": _opportunities(conn, user.id),
        }
