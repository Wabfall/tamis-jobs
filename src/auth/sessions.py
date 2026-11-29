"""Sessions: a token in a cookie, its hash in the database.

A fixed 30-day lifetime, with no extension: extending on every request would
write to the database on every board load, for no gain at this scale.
"""
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Callable

from src.auth.tokens import hash_token, iso, new_token
from src.users import User, UserRepository

SESSION_COOKIE = "jh_session"
SESSION_TTL = timedelta(days=30)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class SessionStore:
    def __init__(self, db, *, clock: Callable[[], datetime] = _utcnow):
        self._db = db
        self._users = UserRepository(db)
        self._clock = clock

    def create(self, user_id: int, *, impersonator_id: int | None = None) -> str:
        token = new_token()
        now = self._clock()
        with self._db._conn() as conn:
            conn.execute(
                """INSERT INTO sessions
                       (token_hash, user_id, impersonator_id, created_at,
                        expires_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (hash_token(token), user_id, impersonator_id, iso(now),
                 iso(now + SESSION_TTL)))
        return token

    def resolve(self, token) -> tuple[User, User | None] | None:
        """(user, possible impersonator), or None.

        Reads the account again on every request: deactivating someone, or
        removing the rights of an admin viewing "as", takes effect at once,
        without waiting for the cookie to expire.
        """
        # Same guard as OneTimeTokens.peek/consume (Task 5): a non-str token
        # must not crash here, just be refused. This path is called on every
        # request, unlike single-use tokens.
        if not isinstance(token, str) or not token:
            return None
        digest = hash_token(token)
        with self._db._conn() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE token_hash = ?",
                               (digest,)).fetchone()
            if row is None:
                return None
            if row["expires_at"] <= iso(self._clock()):
                try:
                    conn.execute("DELETE FROM sessions WHERE token_hash = ?",
                                 (digest,))
                except sqlite3.OperationalError:
                    # Database locked by another writer (sqlite3 CLI,
                    # snapshot): the contract "expired => None" holds anyway,
                    # the row will go on the next pass. Without this net, an
                    # exception would go up into the middleware (async,
                    # synchronous call) and freeze the event loop for the
                    # busy_timeout instead of returning a plain 302 to the
                    # sign-in page.
                    pass
                return None
        user = self._users.get(row["user_id"])
        if user is None or not user.is_active:
            return None
        impersonator = None
        if row["impersonator_id"] is not None:
            impersonator = self._users.get(row["impersonator_id"])
            if (impersonator is None or not impersonator.is_active
                    or not impersonator.is_admin):
                return None
        return user, impersonator

    def revoke(self, token: str) -> None:
        if not isinstance(token, str) or not token:
            return
        with self._db._conn() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?",
                         (hash_token(token),))

    def revoke_all(self, user_id: int) -> None:
        """Closes all of an account's sessions: its own, and those it opened
        while impersonating someone else.

        The same flaw as the one fixed in `ensure_owner` (Task 4): an
        impersonation session carries user_id = victim, impersonator_id =
        this account. A plain `WHERE user_id = ?` would let it live, and the
        impersonation exit route (the only write the middleware lets through
        under impersonation) would then return a fresh, complete session on
        the account believed closed — after a password reset or the
        deactivation of the attacking account.
        """
        with self._db._conn() as conn:
            conn.execute(
                "DELETE FROM sessions WHERE user_id = ? OR impersonator_id = ?",
                (user_id, user_id))


def set_session_cookie(response, token: str) -> None:
    # Secure: the board is only served over https behind Caddy. Locally,
    # browsers accept a Secure cookie on http://localhost.
    response.set_cookie(
        SESSION_COOKIE, token, max_age=int(SESSION_TTL.total_seconds()),
        httponly=True, secure=True, samesite="Lax", path="/board")


def clear_session_cookie(response) -> None:
    response.set_cookie(SESSION_COOKIE, "", max_age=0, httponly=True,
                        secure=True, samesite="Lax", path="/board")
