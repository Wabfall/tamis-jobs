"""Tokens: those of session cookies and those of single-use links.

The database never stores a token, only its sha256: a copy of `jobs.db` (it
travels as a snapshot to the workstation) gives access to no account. sha256
and not argon2: the token has 256 bits of entropy, there is nothing to slow
down.

The SQL comparison (`WHERE token_hash = ?`) is not constant-time, on
purpose. Constant time protects against an attacker who would shrink a
search space down to a crossable one by observing, guess after guess, which
prefix takes longer to refuse. That matters for a password (dictionary) or a
short HMAC signature. Here the space to cross stays the 256 bits of entropy
of the token itself (secrets.token_urlsafe(32)): even a perfect timing
channel, which would leak the stored sha256 byte by byte (already hardly
credible remotely on an indexed primary key lookup), would only give the
hash, never the clear token to submit — sha256 has no known inverse.
Nothing to gain, so nothing to protect with constant time.
"""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Callable

PURPOSES = ("invite", "reset", "telegram", "gmail", "verify")


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def iso(moment: datetime) -> str:
    """Fixed width: dates compare in SQL as strings.

    Requires a timezone-aware date: a naive date would be reinterpreted by
    `astimezone()` as the server's local time, a silent shift rather than a
    loud error. As `issue`, `peek` and `consume` all go through this function
    to date or compare, the guard here is enough to protect all three.
    """
    if moment.tzinfo is None:
        raise ValueError(
            "naive date: issue/peek/consume require a timezone-aware clock")
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class OneTimeTokens:
    """Invitations, resets and Telegram links: a single mechanism."""

    def __init__(self, db, *, clock: Callable[[], datetime] = _utcnow):
        self._db = db
        self._clock = clock

    def issue(self, purpose: str, *, email: str | None = None,
              user_id: int | None = None, created_by: int | None = None,
              ttl: timedelta) -> str:
        if purpose not in PURPOSES:
            raise ValueError(f"unknown purpose: {purpose!r}")
        if purpose == "invite" and not email:
            raise ValueError("an invitation carries an address")
        if purpose in ("reset", "telegram", "gmail", "verify") and user_id is None:
            raise ValueError(f"a {purpose!r} link carries an account")
        if ttl <= timedelta(0):
            raise ValueError("ttl must be strictly positive")
        token = new_token()
        address = email.strip().lower() if email else None
        with self._db._conn() as conn:
            if purpose == "invite":
                # One live invitation per address (audit bug 15): inviting the
                # same email again revokes the earlier link, which may have
                # gone to a wrong or old inbox. Marked used, like a consumed
                # link, so `peek` and `consume` refuse it alike.
                conn.execute(
                    """UPDATE one_time_tokens SET used_at = ?
                       WHERE purpose = 'invite' AND email = ?
                         AND used_at IS NULL""",
                    (iso(self._clock()), address))
            conn.execute(
                """INSERT INTO one_time_tokens
                       (token_hash, purpose, email, user_id, created_by,
                        expires_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (hash_token(token), purpose, address, user_id,
                 created_by, iso(self._clock() + ttl)))
        return token

    def peek(self, token: str, purpose: str) -> dict | None:
        """The row of a link still valid, without consuming it."""
        # Same guard as verify_password (Task 1): a non-str token must not
        # crash here, just be refused like an unknown token.
        if not isinstance(token, str) or not token:
            return None
        with self._db._conn() as conn:
            row = conn.execute(
                """SELECT * FROM one_time_tokens
                   WHERE token_hash = ? AND purpose = ? AND used_at IS NULL
                     AND expires_at > ?""",
                (hash_token(token), purpose, iso(self._clock()))).fetchone()
        return dict(row) if row else None

    def consume(self, token: str, purpose: str) -> dict | None:
        """Marks the link used and returns its row, or None.

        A single conditional UPDATE: two simultaneous clicks on the same
        invitation cannot create two accounts, only one sees
        `rowcount == 1`. An unknown token, an already consumed token and an
        expired token are indistinguishable: all three return None.
        """
        # Same guard as verify_password (Task 1): a non-str token must not
        # crash here, just be refused like an unknown token.
        if not isinstance(token, str) or not token:
            return None
        now = iso(self._clock())
        digest = hash_token(token)
        with self._db._conn() as conn:
            cursor = conn.execute(
                """UPDATE one_time_tokens SET used_at = ?
                   WHERE token_hash = ? AND purpose = ? AND used_at IS NULL
                     AND expires_at > ?""",
                (now, digest, purpose, now))
            if cursor.rowcount != 1:
                return None
            row = conn.execute(
                "SELECT * FROM one_time_tokens WHERE token_hash = ?",
                (digest,)).fetchone()
        return dict(row)
