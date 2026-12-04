"""Outlook, Hotmail, Live, Microsoft 365: one "Sign in with Microsoft".

The application password asked too much of people (find the setting, turn on
two-step verification, copy a code). Microsoft's consent gives a refresh
token instead; the IMAP client of `imap.py` signs in with it (XOAUTH2), so
the reading itself stays the one IMAP boxes already have: only what the
query names is downloaded, read-only, INBOX.

Needs an app registration in Azure ("Accounts in any organizational
directory and personal Microsoft accounts"), redirect URI
`<board origin>/board/account/microsoft/callback`, delegated permissions
`IMAP.AccessAsUser.All`, `offline_access`, `openid`, `email`; then
`MS_MAIL_CLIENT_ID` / `MS_MAIL_CLIENT_SECRET` in the environment. The refresh
token is kept encrypted like the others (`GMAIL_TOKEN_KEY`). Microsoft
rotates it on each use: the new one replaces the old.
"""
import base64
import json
import logging
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlencode

import aiohttp

from src.mail.gmail import GmailUnavailable

logger = logging.getLogger(__name__)

AUTH_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
TOKEN_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
SCOPE = "offline_access openid email https://outlook.office.com/IMAP.AccessAsUser.All"
CALLBACK_PATH = "/board/account/microsoft/callback"
IMAP_HOST = "outlook.office365.com"
# A refused refresh: the same meaning as Gmail's dead token.
REFUSED = 401


@dataclass(frozen=True)
class MicrosoftApp:
    client_id: str
    client_secret: str

    @classmethod
    def from_env(cls, env=None) -> "MicrosoftApp | None":
        env = os.environ if env is None else env
        client_id, secret = env.get("MS_MAIL_CLIENT_ID"), env.get("MS_MAIL_CLIENT_SECRET")
        return cls(client_id, secret) if client_id and secret else None

    def consent_url(self, redirect_uri: str, state: str) -> str:
        return AUTH_URL + "?" + urlencode({
            "client_id": self.client_id, "redirect_uri": redirect_uri,
            "response_type": "code", "scope": SCOPE, "state": state,
            "response_mode": "query", "prompt": "select_account"})

    def refresh(self, refresh_token: str, *, opener=None) -> tuple[str, str]:
        """(access token, refresh token to keep). Blocking: called from the
        IMAP thread. Raises `GmailUnavailable` (401 when the grant is dead)."""
        body = urlencode({"client_id": self.client_id, "client_secret": self.client_secret,
                          "grant_type": "refresh_token", "refresh_token": refresh_token,
                          "scope": SCOPE}).encode()
        request = urllib.request.Request(TOKEN_URL, data=body, method="POST")
        try:
            with (opener or urllib.request.urlopen)(request, timeout=15) as response:
                payload = json.loads(response.read().decode())
        except urllib.error.HTTPError as e:
            # 400 invalid_grant: revoked, expired, password changed.
            raise GmailUnavailable(f"Microsoft refused the token: HTTP {e.code}",
                                   status=REFUSED if e.code in (400, 401) else e.code) from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise GmailUnavailable(f"Microsoft unreachable: {type(e).__name__}") from None
        access = payload.get("access_token")
        if not access:
            raise GmailUnavailable("no access token in Microsoft's answer")
        return access, payload.get("refresh_token") or refresh_token


def _claims(id_token: str) -> dict:
    """The id token's claims. Not checked: it comes straight from Microsoft's
    token endpoint over TLS, and only gives the address to show."""
    try:
        part = id_token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "==="))
    except (IndexError, ValueError):
        return {}


async def exchange_code(app: MicrosoftApp, code: str, redirect_uri: str, *,
                        session=None) -> tuple[str, str]:
    """(refresh token, mailbox address) for a consent code."""
    own = session is None
    session = session or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
    try:
        async with session.post(TOKEN_URL, data={
                "client_id": app.client_id, "client_secret": app.client_secret,
                "code": code, "redirect_uri": redirect_uri,
                "grant_type": "authorization_code", "scope": SCOPE}) as response:
            if response.status != 200:
                raise ValueError(f"token refused: HTTP {response.status}")
            payload = await response.json()
    finally:
        if own:
            await session.close()
    refresh = payload.get("refresh_token")
    claims = _claims(payload.get("id_token") or "")
    address = claims.get("email") or claims.get("preferred_username") or ""
    if not refresh or not address:
        raise ValueError("no refresh token or address in the answer")
    return refresh, address


def xoauth2(username: str, access_token: str) -> bytes:
    return f"user={username}\x01auth=Bearer {access_token}\x01\x01".encode()


