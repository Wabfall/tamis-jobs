# src/admin_audit.py
"""What the admins did, and to whom.

A log in the database rather than in the logs: the container's logs rotate, and
the admin page must be able to show it. The tool never modifies nor purges it.
"""
from datetime import datetime, timezone

# A closed list, so that the page can name each action and a typo in a handler
# shows at the first test rather than in production.
ACTIONS = (
    "invite", "reset_link",
    "activate", "deactivate",
    "promote", "demote",
    "budget", "delete",
    # Batch 3 of open expectations: exemption, one-off top-up, settings (new
    # accounts' budget, global cap).
    "budget_exempt", "credit", "budget_settings",
    "impersonate", "impersonate_end",
    # Consultation alone: an account's criteria, ratings, applications and
    # opportunities are as sensitive as what "view as" shows, and that one is
    # logged.
    "view",
)


def log(db, *, actor_id: int | None, action: str,
        target_id: int | None = None, target_email: str | None = None,
        detail: str | None = None) -> None:
    if action not in ACTIONS:
        raise ValueError(f"action d'audit inconnue : {action!r}")
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO admin_audit (at, actor_id, action, target_id,"
            " target_email, detail) VALUES (?, ?, ?, ?, ?, ?)",
            (datetime.now(timezone.utc).isoformat(timespec="seconds"),
             actor_id, action, target_id, target_email, detail),
        )


def recent(db, *, limit: int = 100) -> list[dict]:
    """The last entries, the most recent first, with the admin's name.

    Sorted on `id` and not on `at`: two actions in the same second keep their
    order.
    """
    with db._conn() as conn:
        rows = conn.execute("""
            SELECT a.id, a.at, a.action, a.actor_id,
                   u.display_name AS actor_name,
                   a.target_id, a.target_email, a.detail
            FROM admin_audit a LEFT JOIN users u ON u.id = a.actor_id
            ORDER BY a.id DESC LIMIT ?
        """, (limit,)).fetchall()
    return [dict(row) for row in rows]
