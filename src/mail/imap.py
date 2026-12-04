"""Any mailbox, through IMAP and an application password.

Gmail has its OAuth flow (`accounts.py`); Outlook, Fastmail, Proton Bridge,
a school's mailbox have IMAP. The account gives a server, a login and an
*application password* — the one the provider issues for one program and that
can be withdrawn alone — never its main password.

Same contract as `GmailClient`: `configured`, `truncated`, and `fetch(query,
limit)` that reads the Gmail-syntax query `query.build_query` writes. The
query is the safeguard here too: it is turned into one IMAP SEARCH per term
(a sender, a company between quotes), so only what it designates is
downloaded — the rest of the mailbox stays on the server. SEARCH dates are
whole days: the window is cut to the second afterwards, on the received date.

Read-only: the box is opened with EXAMINE and bodies are fetched with
BODY.PEEK, so nothing is even marked as read. INBOX only.

The password is kept encrypted (Fernet, the `GMAIL_TOKEN_KEY` key), like
Gmail's tokens, and never written to the logs.
"""
import asyncio
import email
import email.policy
import imaplib
import logging
import os
import re
import socket
import ssl
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from cryptography.fernet import Fernet, InvalidToken

from src.mail.accounts import KEY_ENV, _now
from src.mail import microsoft
from src.mail.gmail import Email, GmailUnavailable, _entities, _from_html

logger = logging.getLogger(__name__)

# The servers people ask for most, so the form can fill the host in from the
# address. Anything else is typed.
KNOWN_HOSTS = {
    "outlook.com": "outlook.office365.com", "hotmail.com": "outlook.office365.com",
    "hotmail.fr": "outlook.office365.com", "live.com": "outlook.office365.com",
    "live.fr": "outlook.office365.com", "msn.com": "outlook.office365.com",
    "gmail.com": "imap.gmail.com", "googlemail.com": "imap.gmail.com",
    "yahoo.com": "imap.mail.yahoo.com", "yahoo.fr": "imap.mail.yahoo.com",
    "icloud.com": "imap.mail.me.com", "me.com": "imap.mail.me.com",
    "fastmail.com": "imap.fastmail.com", "gmx.fr": "imap.gmx.net",
    "gmx.com": "imap.gmx.net", "orange.fr": "imap.orange.fr",
    "free.fr": "imap.free.fr", "laposte.net": "imap.laposte.net",
    "sfr.fr": "imap.sfr.fr", "wanadoo.fr": "imap.orange.fr",
    "outlook.fr": "outlook.office365.com", "mac.com": "imap.mail.me.com",
}

# 401 for "the server refused the login": the same meaning as Gmail's dead
# token, so the hourly task stops and tells the account once.
REFUSED = 401

_TERM = re.compile(r'from:([^\s()]+)|"([^"]*)"|after:(\d+)|before:(\d+)')
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep",
           "Oct", "Nov", "Dec")


# What the box asks for, per provider: Google and Microsoft have a sign-in
# button; Apple and Yahoo only take an application password, made on the
# page given here; French ISPs take the usual mail password.
PROVIDERS = {
    "gmail.com": ("Google", "oauth-google", "https://myaccount.google.com/apppasswords"),
    "googlemail.com": ("Google", "oauth-google", "https://myaccount.google.com/apppasswords"),
    "outlook.com": ("Microsoft", "oauth-microsoft", ""), "outlook.fr": ("Microsoft", "oauth-microsoft", ""),
    "hotmail.com": ("Microsoft", "oauth-microsoft", ""), "hotmail.fr": ("Microsoft", "oauth-microsoft", ""),
    "live.com": ("Microsoft", "oauth-microsoft", ""), "live.fr": ("Microsoft", "oauth-microsoft", ""),
    "msn.com": ("Microsoft", "oauth-microsoft", ""),
    "icloud.com": ("iCloud", "app", "https://account.apple.com/account/manage"),
    "me.com": ("iCloud", "app", "https://account.apple.com/account/manage"),
    "mac.com": ("iCloud", "app", "https://account.apple.com/account/manage"),
    "yahoo.com": ("Yahoo", "app", "https://login.yahoo.com/account/security/app-passwords"),
    "yahoo.fr": ("Yahoo", "app", "https://login.yahoo.com/account/security/app-passwords"),
    "fastmail.com": ("Fastmail", "app", "https://app.fastmail.com/settings/security/apps"),
    "orange.fr": ("Orange", "regular", ""), "wanadoo.fr": ("Orange", "regular", ""),
    "free.fr": ("Free", "regular", ""), "laposte.net": ("La Poste", "regular", ""),
    "sfr.fr": ("SFR", "regular", ""), "gmx.fr": ("GMX", "regular", ""), "gmx.com": ("GMX", "regular", ""),
}


def provider_of(address: str) -> dict:
    domain = address.rpartition("@")[2].strip().lower()
    name, kind, url = PROVIDERS.get(domain, ("", "app", ""))
    return {"host": guess_host(address), "provider": name, "kind": kind, "help_url": url}


def guess_host(address: str) -> str:
    domain = address.rpartition("@")[2].strip().lower()
    return KNOWN_HOSTS.get(domain, f"imap.{domain}" if domain else "")


def parse_query(query: str) -> tuple[list[str], list[str], datetime | None,
                                     datetime | None]:
    """(senders, phrases, after, before) of a `build_query` string."""
    senders: list[str] = []
    phrases: list[str] = []
    after = before = None
    for sender, phrase, since, until in _TERM.findall(query or ""):
        if sender:
            senders.append(sender)
        elif since:
            after = datetime.fromtimestamp(int(since), timezone.utc)
        elif until:
            before = datetime.fromtimestamp(int(until), timezone.utc)
        elif phrase.strip():
            phrases.append(phrase.strip())
    return senders, phrases, after, before


def _day(moment: datetime) -> str:
    """An IMAP date (`01-Dec-2026`), whatever the process locale."""
    return f"{moment.day:02d}-{_MONTHS[moment.month - 1]}-{moment.year}"


def _quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _received(message, fallback: datetime) -> datetime:
    try:
        moment = parsedate_to_datetime(message.get("Date", ""))
    except (TypeError, ValueError, IndexError):
        return fallback
    if moment is None:
        return fallback
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _text(message) -> str:
    part = message.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        content = part.get_content()
    except (LookupError, ValueError, AssertionError):
        payload = part.get_payload(decode=True) or b""
        content = payload.decode("utf-8", "replace")
    if not isinstance(content, str):
        return ""
    if part.get_content_type() == "text/html":
        return _from_html(content)
    return _entities(content)


def to_email(raw: bytes, uid: str) -> Email:
    """An `Email` from an RFC 822 message."""
    message = email.message_from_bytes(raw, policy=email.policy.default)
    message_id = str(message.get("Message-ID", "") or "").strip()
    references = str(message.get("References", "") or "").split()
    thread = references[0] if references else str(
        message.get("In-Reply-To", "") or "").strip()
    return Email(
        # The prefix keeps an IMAP id from ever meeting a Gmail id.
        message_id="imap:" + (message_id or f"uid-{uid}"),
        thread_id="imap:" + (thread or message_id or f"uid-{uid}"),
        sender=str(message.get("From", "") or ""),
        subject=str(message.get("Subject", "") or ""),
        body=_text(message),
        received_at=_received(message, datetime.now(timezone.utc)),
    )


class ImapClient:
    def __init__(self, host: str, port: int, username: str, password: str,
                 timeout: int = 30, *, connect=None, oauth=None):
        self.host, self.port = host, int(port or 993)
        self._username, self._password = username, password
        # A callable giving a fresh access token (Microsoft): signs in with
        # XOAUTH2 instead of the password.
        self._oauth = oauth
        self._timeout = timeout
        # Injectable so the tests talk to a fake server.
        self._connect = connect or (lambda: imaplib.IMAP4_SSL(
            self.host, self.port, ssl_context=ssl.create_default_context(),
            timeout=self._timeout))
        self.truncated = False

    @property
    def configured(self) -> bool:
        return bool(self.host and self._username and (self._password or self._oauth))

    async def fetch(self, query: str, limit: int = 50) -> list[Email]:
        self.truncated = False
        senders, phrases, after, before = parse_query(query)
        if not (senders or phrases):
            # No term: the query would designate the whole mailbox.
            return []
        return await asyncio.to_thread(self._fetch, senders, phrases, after,
                                       before, limit)

    def check(self) -> None:
        """Logs in and opens INBOX, or raises `GmailUnavailable`."""
        conn = self._open()
        try:
            conn.logout()
        except (imaplib.IMAP4.error, OSError):
            pass

    def _open(self):
        try:
            conn = self._connect()
        except (OSError, socket.timeout, ssl.SSLError, imaplib.IMAP4.error) as e:
            raise GmailUnavailable(f"IMAP server unreachable: {type(e).__name__}") from None
        try:
            if self._oauth is not None:
                token = self._oauth()      # GmailUnavailable when refused
                conn.authenticate("XOAUTH2", lambda _: microsoft.xoauth2(self._username, token))
            else:
                conn.login(self._username, self._password)
        except imaplib.IMAP4.error:
            raise GmailUnavailable("IMAP login refused", status=REFUSED) from None
        except OSError as e:
            raise GmailUnavailable(f"IMAP login failed: {type(e).__name__}") from None
        try:
            status, _ = conn.select("INBOX", readonly=True)
        except (imaplib.IMAP4.error, OSError) as e:
            raise GmailUnavailable(f"INBOX unreadable: {type(e).__name__}") from None
        if status != "OK":
            raise GmailUnavailable("INBOX unreadable")
        return conn

    def _search(self, conn, dates: list[str], key: str, value: str) -> set[bytes]:
        if value.isascii():
            status, data = conn.uid("SEARCH", *dates, key, _quoted(value))
        else:
            # A literal, the only way to send UTF-8 to SEARCH.
            conn.literal = value.encode()
            status, data = conn.uid("SEARCH", "CHARSET", "UTF-8", *dates, key)
        if status != "OK":
            raise GmailUnavailable(f"SEARCH refused for {key}")
        return set((data[0] or b"").split()) if data else set()

    def _fetch(self, senders, phrases, after, before, limit) -> list[Email]:
        conn = self._open()
        try:
            dates: list[str] = []
            if after:
                dates += ["SINCE", _day(after - timedelta(days=1))]
            if before:
                dates += ["BEFORE", _day(before + timedelta(days=1))]
            uids: set[bytes] = set()
            try:
                for sender in senders:
                    uids |= self._search(conn, dates, "FROM", sender)
                for phrase in phrases:
                    uids |= self._search(conn, dates, "TEXT", phrase)
                found = []
                # Highest UID first: the most recent, like Gmail.
                for uid in sorted(uids, key=int, reverse=True):
                    status, data = conn.uid("FETCH", uid, "(BODY.PEEK[])")
                    raw = next((part[1] for part in data or []
                                if isinstance(part, tuple)), None)
                    if status != "OK" or not raw:
                        continue
                    try:
                        mail = to_email(raw, uid.decode())
                    except Exception:
                        logger.warning("IMAP: message %s unreadable, skipped", uid)
                        continue
                    if after and mail.received_at <= after:
                        continue
                    if before and mail.received_at >= before:
                        continue
                    found.append(mail)
                    if len(found) > limit:
                        break
            except (imaplib.IMAP4.error, OSError) as e:
                raise GmailUnavailable(f"IMAP read failed: {type(e).__name__}") from None
        finally:
            try:
                conn.logout()
            except (imaplib.IMAP4.error, OSError):
                pass
        found.sort(key=lambda mail: mail.received_at, reverse=True)
        self.truncated = len(found) > limit
        return found[:limit]


# --- storage -------------------------------------------------------------------

def cipher_from_env(env=None) -> Fernet | None:
    """The key that encrypts mailbox secrets, or None (IMAP then off)."""
    env = os.environ if env is None else env
    key = env.get(KEY_ENV)
    if not key:
        return None
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError):
        return None


class ImapAccounts:
    """The `user_imap` repository.

    `auth` says how the box signs in: "password" (an application password)
    or "microsoft" (a refresh token from "Sign in with Microsoft"); the
    secret is in `password_enc` either way, encrypted.
    """

    def __init__(self, db, cipher: Fernet, microsoft_app=None):
        self._db = db
        self._cipher = cipher
        self._microsoft = microsoft_app

    def save(self, user_id: int, *, host: str, port: int, username: str,
             password: str, auth: str = "password") -> None:
        with self._db._conn() as conn:
            conn.execute(
                """INSERT INTO user_imap (user_id, host, port, username,
                       password_enc, connected_at, last_ok_at, last_error, auth)
                   VALUES (?,?,?,?,?,?,NULL,NULL,?)
                   ON CONFLICT(user_id) DO UPDATE SET
                       host = excluded.host, port = excluded.port,
                       username = excluded.username,
                       password_enc = excluded.password_enc,
                       connected_at = excluded.connected_at,
                       auth = excluded.auth,
                       last_error = NULL""",
                (user_id, host, int(port), username,
                 self._cipher.encrypt(password.encode()).decode(), _now(), auth))

    def _replace_secret(self, user_id: int, secret: str) -> None:
        """Microsoft hands a new refresh token on each use: keep the last."""
        with self._db._conn() as conn:
            conn.execute("UPDATE user_imap SET password_enc = ? WHERE user_id = ?",
                         (self._cipher.encrypt(secret.encode()).decode(), user_id))

    def get(self, user_id: int) -> dict | None:
        with self._db._conn() as conn:
            row = conn.execute(
                "SELECT host, port, username, connected_at, last_ok_at, last_error, auth "
                "FROM user_imap WHERE user_id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    def delete(self, user_id: int) -> None:
        with self._db._conn() as conn:
            conn.execute("DELETE FROM user_imap WHERE user_id = ?", (user_id,))

    def connected_ids(self) -> list[int]:
        with self._db._conn() as conn:
            rows = conn.execute(
                "SELECT user_id FROM user_imap WHERE last_error IS NULL "
                "OR last_error != 'revoked' ORDER BY user_id").fetchall()
        return [r["user_id"] for r in rows]

    def mark(self, user_id: int, *, error: str | None) -> bool:
        """Records a cycle's outcome; True when the error is new."""
        with self._db._conn() as conn:
            before = conn.execute("SELECT last_error FROM user_imap WHERE user_id = ?",
                                  (user_id,)).fetchone()
            if error is None:
                conn.execute("UPDATE user_imap SET last_ok_at = ?, last_error = NULL "
                             "WHERE user_id = ?", (_now(), user_id))
            else:
                conn.execute("UPDATE user_imap SET last_error = ? WHERE user_id = ?",
                             (error, user_id))
        return error is not None and (before is None or before["last_error"] != error)

    def client_for(self, user_id: int) -> ImapClient | None:
        with self._db._conn() as conn:
            row = conn.execute(
                "SELECT host, port, username, password_enc, auth FROM user_imap "
                "WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            return None
        try:
            secret = self._cipher.decrypt(row["password_enc"].encode()).decode()
        except InvalidToken:
            return None
        if row["auth"] != "microsoft":
            return ImapClient(row["host"], row["port"], row["username"], secret)
        app = self._microsoft
        if app is None:         # the server lost its Microsoft client
            return None
        held = {"refresh": secret}

        def access() -> str:
            token, refresh = app.refresh(held["refresh"])
            if refresh != held["refresh"]:
                held["refresh"] = refresh
                self._replace_secret(user_id, refresh)
            return token
        return ImapClient(row["host"], row["port"], row["username"], "", oauth=access)
