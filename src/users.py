"""The board's accounts.

This module only imports `Database` for annotations: `src.migrations`
imports it, and `src.database` imports `src.migrations`. A real import would
make a loop.
"""
from __future__ import annotations

import functools
import math
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from src import llm_usage
from src.i18n import LANGUAGES, lazy
from src.auth.passwords import (MIN_PASSWORD_LENGTH, hash_password,
                                is_argon2_hash, verify_password)

if TYPE_CHECKING:
    from src.database import Database

OWNER_USER_ID = 1

# Account no. 1 is born in migration 1 with these values: no password checks
# against "!", so nobody signs in to it until the environment has given it
# credentials (`ensure_owner`). The address is a stored placeholder: it
# stays as written.
PLACEHOLDER_EMAIL = "proprietaire@localhost"
OWNER_PLACEHOLDER_NAME = "Propriétaire"
UNUSABLE_PASSWORD = "!"

def user_state_key(user_id: int, key: str) -> str:
    """The `state` key of a personal cursor. Two users must never share a
    mail reading window or a pause."""
    return f"user:{user_id}:{key}"


@dataclass(frozen=True)
class User:
    id: int
    email: str
    display_name: str
    is_admin: bool
    is_active: bool
    telegram_chat_id: str | None
    llm_budget_eur_month: float
    created_at: str
    last_login_at: str | None
    # Exempt: its cap never stops it (account no. 1 by default, migration
    # 40). It still gets its share of the costs, so that the admin sees what
    # it consumes.
    budget_exempt: bool = False
    # The interface language ("fr", "en"), or None while not chosen.
    language: str | None = None
    # When the account proved it receives mail at `email` (migration 52).
    email_verified_at: str | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalise_email(email: str) -> str:
    # A non-str email (None from an empty form, for instance) must not crash
    # here: same guard as `verify_password` (Task 1).
    return str(email or "").strip().lower()


def _is_valid_email(email: str) -> bool:
    """Minimal validation, not an RFC 5322 regex: refuses inner whitespace
    (a line break would end up in an SMTP header in batch 6) and requires a
    non-empty local part and domain on either side of a single `@`."""
    if any(c.isspace() for c in email):
        return False
    local, sep, domain = email.partition("@")
    return bool(sep) and bool(local) and bool(domain) and "@" not in domain


def _row_to_user(row) -> User:
    return User(
        id=row["id"], email=row["email"], display_name=row["display_name"],
        is_admin=bool(row["is_admin"]), is_active=bool(row["is_active"]),
        telegram_chat_id=row["telegram_chat_id"],
        llm_budget_eur_month=row["llm_budget_eur_month"],
        created_at=row["created_at"], last_login_at=row["last_login_at"],
        budget_exempt=bool(row["budget_exempt"]),
        language=row["language"] if "language" in row.keys() else None,
        email_verified_at=(row["email_verified_at"]
                           if "email_verified_at" in row.keys() else None),
    )


@functools.lru_cache(maxsize=1)
def _decoy_hash() -> str:
    """A hash with no account behind it. Checking against it when the email
    is unknown gives the response the same duration as a real attempt:
    otherwise the response time would tell which addresses have an
    account."""
    return hash_password("decoy-" + secrets.token_hex(8))


class UserRepository:
    def __init__(self, db: Database):
        self._db = db

    def _one(self, sql: str, params: tuple) -> User | None:
        with self._db._conn() as conn:
            row = conn.execute(sql, params).fetchone()
        return _row_to_user(row) if row else None

    def _many(self, sql: str) -> list[User]:
        with self._db._conn() as conn:
            rows = conn.execute(sql).fetchall()
        return [_row_to_user(r) for r in rows]

    def _write(self, sql: str, params: tuple) -> None:
        with self._db._conn() as conn:
            conn.execute(sql, params)

    def get(self, user_id: int) -> User | None:
        return self._one("SELECT * FROM users WHERE id = ?", (user_id,))

    def get_by_email(self, email: str) -> User | None:
        return self._one("SELECT * FROM users WHERE email = ?",
                         (normalise_email(email),))

    def get_by_chat_id(self, chat_id: str) -> User | None:
        return self._one(
            "SELECT * FROM users WHERE telegram_chat_id = ? AND is_active = 1",
            (str(chat_id),))

    def list_all(self) -> list[User]:
        return self._many("SELECT * FROM users ORDER BY id")

    def list_active(self) -> list[User]:
        return self._many("SELECT * FROM users WHERE is_active = 1 ORDER BY id")

    def create(self, email: str, display_name: str, password: str,
               *, is_admin: bool = False) -> User:
        email = normalise_email(email)
        name = display_name.strip()
        if not _is_valid_email(email):
            raise ValueError(lazy("invalid email address"))
        if not name:
            raise ValueError(lazy("empty name"))
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(lazy(
                "password too short (at least {min} characters)",
                min=MIN_PASSWORD_LENGTH))
        hashed = hash_password(password)
        try:
            with self._db._conn() as conn:
                cursor = conn.execute(
                    """INSERT INTO users
                           (email, display_name, password_hash, is_admin,
                            created_at, llm_budget_eur_month)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (email, name, hashed, int(is_admin), _now(),
                     llm_usage.default_budget(self._db)))
                user_id = cursor.lastrowid
        except sqlite3.IntegrityError:
            raise ValueError(lazy(
                "an account already exists for this address")) from None
        return self.get(user_id)

    def set_password(self, user_id: int, password: str) -> None:
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(lazy(
                "password too short (at least {min} characters)",
                min=MIN_PASSWORD_LENGTH))
        self._write("UPDATE users SET password_hash = ? WHERE id = ?",
                    (hash_password(password), user_id))

    def mark_email_verified(self, user_id: int, email: str) -> bool:
        """Records that the account receives mail at `email`. Only if that is
        still its address: a link sent before a change proves nothing about
        the new one. Returns whether the account is now confirmed."""
        with self._db._conn() as conn:
            conn.execute(
                """UPDATE users SET email_verified_at = COALESCE(email_verified_at, ?)
                   WHERE id = ? AND email = ?""",
                (_now(), user_id, normalise_email(email)))
            row = conn.execute(
                "SELECT email_verified_at FROM users WHERE id = ? AND email = ?",
                (user_id, normalise_email(email))).fetchone()
        return bool(row and row["email_verified_at"])

    def set_active(self, user_id: int, active: bool) -> None:
        self._write("UPDATE users SET is_active = ? WHERE id = ?",
                    (int(active), user_id))

    def set_admin(self, user_id: int, admin: bool) -> None:
        self._write("UPDATE users SET is_admin = ? WHERE id = ?",
                    (int(admin), user_id))

    def set_budget(self, user_id: int, eur_month: float) -> None:
        # Conversion comes before the check: comparing a string with 0
        # raises TypeError before it could even be refused cleanly.
        value = float(eur_month)
        if not math.isfinite(value) or value < 0:
            raise ValueError(lazy("invalid budget"))
        self._write("UPDATE users SET llm_budget_eur_month = ? WHERE id = ?",
                    (value, user_id))

    def set_budget_exempt(self, user_id: int, exempt: bool) -> None:
        self._write("UPDATE users SET budget_exempt = ? WHERE id = ?",
                    (int(exempt), user_id))

    def set_chat_id(self, user_id: int, chat_id: str | None) -> None:
        try:
            self._write("UPDATE users SET telegram_chat_id = ? WHERE id = ?",
                        (None if chat_id is None else str(chat_id), user_id))
        except sqlite3.IntegrityError:
            raise ValueError(lazy(
                "this Telegram chat is already linked to another account")) from None

    def set_language(self, user_id: int, language: str | None) -> None:
        if language is not None and language not in LANGUAGES:
            raise ValueError(lazy("unsupported language"))
        self._write("UPDATE users SET language = ? WHERE id = ?",
                    (language, user_id))

    def touch_login(self, user_id: int) -> None:
        self._write("UPDATE users SET last_login_at = ? WHERE id = ?",
                    (_now(), user_id))

    def delete(self, user_id: int) -> None:
        if user_id == OWNER_USER_ID:
            # All historical data is attached to it in cascade, and no
            # migration will recreate it: migration 1 is already in the
            # register. Deleting it would make the board silent for good.
            raise ValueError(lazy("account no. 1 cannot be deleted"))
        # `_conn` turns foreign keys on: sessions, verdicts, applications,
        # emails, prospecting and opportunities follow.
        self._write("DELETE FROM users WHERE id = ?", (user_id,))

    def verify(self, email: str, password: str) -> User | None:
        with self._db._conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE email = ?",
                               (normalise_email(email),)).fetchone()
        if (row is None or not row["is_active"]
                or not is_argon2_hash(row["password_hash"])):
            verify_password(_decoy_hash(), password)
            return None
        if not verify_password(row["password_hash"], password):
            return None
        return _row_to_user(row)


def ensure_owner(db: Database, env) -> str:
    """Gives account no. 1 the environment's email and hash.

    Returns the line to log: startup must say whether the owner can sign in,
    otherwise "it works" and "the secret did not arrive" look alike until
    the first attempt.

    Possible quotes are removed: `.env` writes the hash between single
    quotes so that docker compose does not interpret its `$`, and depending
    on the version, compose keeps them or not.
    """
    email = normalise_email(env.get("OWNER_EMAIL") or "")
    hashed = (env.get("OWNER_PASSWORD_HASH") or "").strip().strip("'\"")
    if not email or not hashed:
        return ("account no. 1: OWNER_EMAIL or OWNER_PASSWORD_HASH missing — "
                "nobody can sign in to account no. 1")
    if not is_argon2_hash(hashed):
        return ("account no. 1: OWNER_PASSWORD_HASH is not an argon2id hash "
                "($ eaten by docker compose?) — ignored")
    try:
        with db._conn() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE id = ?",
                               (OWNER_USER_ID,)).fetchone()
            if row is None:
                # Nothing to update: do not lie by returning a success message
                # when the following UPDATE would touch 0 rows.
                return (f"account no. 1: the row id={OWNER_USER_ID} no longer "
                        "exists — nobody can sign in to account no. 1")
            # A new address has proved nothing yet.
            conn.execute(
                """UPDATE users SET email_verified_at = NULL
                   WHERE id = ? AND email != ?""", (OWNER_USER_ID, email))
            conn.execute(
                """UPDATE users SET email = ?, password_hash = ?, is_admin = 1,
                                    is_active = 1
                   WHERE id = ?""", (email, hashed, OWNER_USER_ID))
            if row["password_hash"] != hashed:
                # OR impersonator_id: an impersonation session opened by this
                # account is a way into it, through the impersonation exit
                # route (the only write batch 1's middleware lets through
                # under impersonation). Closing it too is the only way to
                # really cut access to account no. 1 after a password
                # rotation.
                conn.execute(
                    "DELETE FROM sessions WHERE user_id = ? OR impersonator_id = ?",
                    (OWNER_USER_ID, OWNER_USER_ID))
    except sqlite3.IntegrityError:
        return f"account no. 1: {email} already belongs to another account — ignored"
    return f"account no. 1: {email}, credentials read from the environment"
