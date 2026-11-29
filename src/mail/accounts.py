"""Gmail per account: each account connects its own mailbox from the board.

Until now there was one token, account no. 1's, in the environment. Here each
account goes through Google's consent from the board; its refresh token is
kept encrypted in `user_gmail` (Fernet, key `GMAIL_TOKEN_KEY` in the
environment) — never in the clear in the database, which travels as a
snapshot to the workstation, and never in the logs.

The scope stays `gmail.readonly`. The web flow needs an OAuth client of the
"Web application" type whose authorised redirect URI is
`<board origin>/board/account/gmail/callback`; the desktop client of
`scripts/gmail_authorise.py` keeps serving the environment's token.
"""
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlencode

import aiohttp
from cryptography.fernet import Fernet, InvalidToken

from src.mail.gmail import API_URL, TOKEN_URL, GmailClient

logger = logging.getLogger(__name__)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
KEY_ENV = "GMAIL_TOKEN_KEY"
CALLBACK_PATH = "/board/account/gmail/callback"


@dataclass(frozen=True)
class OAuthApp:
    client_id: str
    client_secret: str
    key: bytes
    # The desktop client of `scripts/gmail_authorise.py`: a token refreshes
    # only with the client that issued it, and account no. 1's came from it.
    desktop_id: str = ""
    desktop_secret: str = ""

    @classmethod
    def from_env(cls, env=None) -> "OAuthApp | None":
        """The web client and the encryption key, or None if one is missing.

        `GMAIL_WEB_CLIENT_ID` / `_SECRET` when set (a "Web application"
        client), else the historical `GMAIL_CLIENT_ID` / `_SECRET`.
        """
        env = os.environ if env is None else env
        client_id = env.get("GMAIL_WEB_CLIENT_ID") or env.get("GMAIL_CLIENT_ID")
        secret = env.get("GMAIL_WEB_CLIENT_SECRET") or env.get("GMAIL_CLIENT_SECRET")
        key = env.get(KEY_ENV)
        if not (client_id and secret and key):
            return None
        try:
            Fernet(key.encode())
        except (ValueError, TypeError):
            logger.error("%s is not a valid Fernet key: Gmail per account off",
                         KEY_ENV)
            return None
        return cls(client_id, secret, key.encode(),
                   env.get("GMAIL_CLIENT_ID", ""), env.get("GMAIL_CLIENT_SECRET", ""))

    def encrypt(self, token: str) -> str:
        return Fernet(self.key).encrypt(token.encode()).decode()

    def decrypt(self, stored: str) -> str | None:
        try:
            return Fernet(self.key).decrypt(stored.encode()).decode()
        except InvalidToken:
            return None

    def consent_url(self, redirect_uri: str, state: str) -> str:
        return AUTH_URL + "?" + urlencode({
            "client_id": self.client_id, "redirect_uri": redirect_uri,
            "response_type": "code", "scope": SCOPE, "state": state,
            # offline + consent: the only way to be sure to get a refresh
            # token, including for an account that had already consented.
            "access_type": "offline", "prompt": "consent",
            "include_granted_scopes": "false"})

    def client(self, refresh_token: str, kind: str = "web") -> GmailClient:
        if kind == "desktop" and self.desktop_id:
            return GmailClient(self.desktop_id, self.desktop_secret, refresh_token)
        return GmailClient(self.client_id, self.client_secret, refresh_token)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class GmailAccounts:
    """The `user_gmail` repository."""

    def __init__(self, db, app: OAuthApp):
        self._db = db
        self._app = app

    def save(self, user_id: int, address: str, refresh_token: str, *,
             kind: str = "web") -> None:
        with self._db._conn() as conn:
            conn.execute(
                """INSERT INTO user_gmail
                       (user_id, address, refresh_token_enc, client,
                        connected_at, last_ok_at, last_error)
                   VALUES (?,?,?,?,?,NULL,NULL)
                   ON CONFLICT(user_id) DO UPDATE SET
                       address = excluded.address,
                       refresh_token_enc = excluded.refresh_token_enc,
                       client = excluded.client,
                       connected_at = excluded.connected_at,
                       last_error = NULL""",
                (user_id, address, self._app.encrypt(refresh_token), kind,
                 _now()))

    def get(self, user_id: int) -> dict | None:
        with self._db._conn() as conn:
            row = conn.execute(
                "SELECT address, connected_at, last_ok_at, last_error "
                "FROM user_gmail WHERE user_id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    def token(self, user_id: int) -> str | None:
        with self._db._conn() as conn:
            row = conn.execute(
                "SELECT refresh_token_enc FROM user_gmail WHERE user_id = ?",
                (user_id,)).fetchone()
        return self._app.decrypt(row["refresh_token_enc"]) if row else None

    def delete(self, user_id: int) -> str | None:
        """Removes the row; returns the token so it can be revoked."""
        token = self.token(user_id)
        with self._db._conn() as conn:
            conn.execute("DELETE FROM user_gmail WHERE user_id = ?", (user_id,))
        return token

    def connected_ids(self) -> list[int]:
        """Accounts whose mailbox is connected and not waiting to reconnect."""
        with self._db._conn() as conn:
            rows = conn.execute(
                "SELECT user_id FROM user_gmail WHERE last_error IS NULL "
                "OR last_error != 'revoked' ORDER BY user_id").fetchall()
        return [r["user_id"] for r in rows]

    def mark(self, user_id: int, *, error: str | None) -> bool:
        """Records a cycle's outcome. True when the error is new (to tell the
        user once, not every hour)."""
        with self._db._conn() as conn:
            before = conn.execute(
                "SELECT last_error FROM user_gmail WHERE user_id = ?",
                (user_id,)).fetchone()
            if error is None:
                conn.execute("UPDATE user_gmail SET last_ok_at = ?, last_error = NULL "
                             "WHERE user_id = ?", (_now(), user_id))
            else:
                conn.execute("UPDATE user_gmail SET last_error = ? WHERE user_id = ?",
                             (error, user_id))
        return error is not None and (before is None or before["last_error"] != error)

    def client_for(self, user_id: int) -> GmailClient | None:
        token = self.token(user_id)
        if not token:
            return None
        with self._db._conn() as conn:
            kind = conn.execute("SELECT client FROM user_gmail WHERE user_id = ?",
                                (user_id,)).fetchone()["client"]
        return self._app.client(token, kind)


async def exchange_code(app: OAuthApp, code: str, redirect_uri: str, *,
                        session=None) -> tuple[str, str]:
    """(refresh token, mailbox address) for a consent code.

    Raises ValueError with a short reason; never logs the tokens.
    """
    own = session is None
    session = session or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
    try:
        async with session.post(TOKEN_URL, data={
                "code": code, "client_id": app.client_id,
                "client_secret": app.client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code"}) as response:
            if response.status != 200:
                raise ValueError(f"token refused: HTTP {response.status}")
            payload = await response.json()
        refresh, access = payload.get("refresh_token"), payload.get("access_token")
        if not refresh or not access:
            raise ValueError("no refresh token in the answer")
        async with session.get(f"{API_URL}/profile", headers={
                "Authorization": f"Bearer {access}"}) as response:
            if response.status != 200:
                raise ValueError(f"profile unreadable: HTTP {response.status}")
            address = (await response.json()).get("emailAddress") or ""
        return refresh, address
    finally:
        if own:
            await session.close()


async def revoke(token: str | None, *, session=None) -> None:
    """Revokes a token at Google. Best effort: a failure is only logged."""
    if not token:
        return
    own = session is None
    session = session or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
    try:
        async with session.post(REVOKE_URL, data={"token": token}) as response:
            if response.status not in (200, 400):   # 400: already revoked
                logger.warning("Gmail revocation answered HTTP %s", response.status)
    except Exception as e:
        logger.warning("Gmail revocation failed: %s", e)
    finally:
        if own:
            await session.close()


def adopt_environment_token(db, app: OAuthApp | None, env=None) -> bool:
    """Moves account no. 1's environment token into the table, once.

    The historical `GMAIL_REFRESH_TOKEN` keeps working when the key is
    absent; with the key, it joins the others so a single loop reads every
    mailbox. Its address is unknown until the next consent: "".
    """
    from src.users import OWNER_USER_ID
    env = os.environ if env is None else env
    token = env.get("GMAIL_REFRESH_TOKEN")
    if app is None or not token:
        return False
    accounts = GmailAccounts(db, app)
    if accounts.get(OWNER_USER_ID) is not None:
        return False
    accounts.save(OWNER_USER_ID, "", token, kind="desktop")
    logger.info("Gmail: account no. 1's environment token moved to user_gmail")
    return True
