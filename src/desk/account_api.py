"""My account: password, Gmail, export and deletion, without the admin.

Each of these went through the administrator: a forgotten password, an export
asked for by email, a deletion. They are the account owner's to do.
"""
import asyncio
import io
import json
import logging
import shutil
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiohttp import web

from src import budget, llm_usage
from src.auth import emails
from src.auth.guards import current_user
from src.auth.passwords import MIN_PASSWORD_LENGTH
from src.auth.sessions import (SessionStore,
                               clear_session_cookie, set_session_cookie)
from src.auth.tokens import OneTimeTokens
from src.i18n.web import page as i18n_page
from src.i18n.web import tr
from src.mail import accounts as gmail_accounts
from src.mail import imap as imap_mail
from src.mail import microsoft
from src.users import OWNER_USER_ID, UserRepository

logger = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
GMAIL_APP = web.AppKey("gmail_app", object)
IMAP_CIPHER = web.AppKey("imap_cipher", object)
MICROSOFT_APP = web.AppKey("microsoft_app", object)
PUBLIC_ORIGIN = web.AppKey("public_origin", str)

# The word to type before deleting: a click is not enough for what cannot be
# undone.
DELETE_WORD = {"fr": "SUPPRIMER", "en": "DELETE"}

# Never exported: secrets, and other people's traces.
_NOT_EXPORTED = {"sessions", "one_time_tokens", "user_gmail", "user_imap", "admin_audit",
                 "schema_migrations"}


def _db(request):
    from src.desk.api import DB
    return request.app[DB]


def _letters(request) -> str:
    from src.desk.application_api import _letters
    return _letters(request)


async def _body(request) -> dict:
    from src.desk.api import _json_body
    return await _json_body(request)


def _origin(request) -> str:
    """The board's public origin, for the OAuth redirect (a GET carries no
    Origin header, and behind Caddy `request.scheme` is http)."""
    configured = request.app.get(PUBLIC_ORIGIN)
    if configured:
        return configured.rstrip("/")
    return f"https://{request.host}"


# --- the page ------------------------------------------------------------------

async def page(request):
    return i18n_page(request, STATIC / "account.html")


async def script(request):
    return web.FileResponse(STATIC / "account.js", headers={
        "Content-Type": "application/javascript; charset=utf-8"})


async def account_handler(request):
    user = current_user(request)
    app = request.app.get(GMAIL_APP)
    gmail = None
    if app is not None:
        gmail = gmail_accounts.GmailAccounts(_db(request), app).get(user.id)
    return web.json_response({
        "email": user.email, "display_name": user.display_name,
        "email_verified_at": user.email_verified_at,
        "mail_available": emails.mailer_of(request.app) is not None,
        "telegram_linked": bool(user.telegram_chat_id),
        "is_owner": user.id == OWNER_USER_ID,
        "gmail": {"available": app is not None, "connection": gmail},
        "imap": _imap_state(request, user),
        "llm": _llm_spending(_db(request), user),
    })


def _llm_spending(db, user) -> dict:
    """The reader's own spending on the model: this month by use, against the
    budget, and the three months before. Never someone else's."""
    months = llm_usage.recent_months(count=4)
    return {
        "budget": budget.status(db, user).as_dict(),
        "by_purpose": {k: round(v, 4) for k, v in llm_usage.by_purpose(db, user.id).items()},
        "previous": [{"month": llm_usage.month_key(m),
                      "eur": round(llm_usage.month_cost(db, user.id, now=m), 4)}
                     for m in months[1:]],
    }


# --- email confirmation --------------------------------------------------------

# One confirmation email per account every few minutes: the button must not
# become a way to flood an inbox.
VERIFY_COOLDOWN = timedelta(minutes=5)
_LAST_VERIFY_SENT: dict[int, datetime] = {}


async def verify_email_handler(request):
    """Sends the account a link confirming its address."""
    user = current_user(request)
    if user.email_verified_at:
        return web.json_response({"already": True})
    if emails.mailer_of(request.app) is None:
        return web.json_response(
            {"error": tr("Email is not available on this server.")}, status=503)
    now = datetime.now(timezone.utc)
    last = _LAST_VERIFY_SENT.get(user.id)
    if last is not None and now - last < VERIFY_COOLDOWN:
        return web.json_response(
            {"error": tr("A link was sent a moment ago: check your inbox and spam.")},
            status=429)
    _LAST_VERIFY_SENT[user.id] = now
    sent = await emails.send_verification(
        request.app, OneTimeTokens(_db(request)), user, emails.link_base(request))
    if not sent:
        _LAST_VERIFY_SENT.pop(user.id, None)
        return web.json_response(
            {"error": tr("The email could not be sent. Try again later.")}, status=502)
    return web.json_response({"sent": True})


# --- password ------------------------------------------------------------------

async def password_handler(request):
    """Changes the password; every other session of the account closes."""
    user = current_user(request)
    body = await _body(request)
    current, new, again = (str(body.get(k, "")) for k in
                           ("current", "password", "password2"))
    users = UserRepository(_db(request))
    if await asyncio.to_thread(users.verify, user.email, current) is None:
        return web.json_response(
            {"error": tr("The current password is wrong.")}, status=403)
    if len(new) < MIN_PASSWORD_LENGTH:
        return web.json_response(
            {"error": tr("Password too short: at least 12 characters.")}, status=400)
    if new != again:
        return web.json_response(
            {"error": tr("The two passwords differ.")}, status=400)
    await asyncio.to_thread(users.set_password, user.id, new)
    sessions = SessionStore(_db(request))
    sessions.revoke_all(user.id)
    response = web.json_response({"ok": True})
    set_session_cookie(response, sessions.create(user.id))
    logger.info("account %s changed its password", user.id)
    return response


# --- export --------------------------------------------------------------------

def _user_tables(conn) -> list[str]:
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%'")]
    return [t for t in tables if t not in _NOT_EXPORTED and "user_id" in
            {c[1] for c in conn.execute(f"PRAGMA table_info({t})")}]


def build_export(db, user, letters_dir: str) -> bytes:
    """A zip: one JSON per table, rows of this account only, and its files."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive, db._conn() as conn:
        def rows(sql, args):
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

        def put(name, data):
            archive.writestr(name, json.dumps(data, ensure_ascii=False,
                                              indent=1, default=str))

        put("account.json", {k: v for k, v in rows(
            "SELECT * FROM users WHERE id = ?", (user.id,))[0].items()
            if k != "password_hash"})
        for table in sorted(_user_tables(conn)):
            put(f"{table}.json", rows(f"SELECT * FROM {table} WHERE user_id = ?",
                                      (user.id,)))
        ids = [r["id"] for r in rows(
            "SELECT id FROM outreach_accounts WHERE user_id = ?", (user.id,))]
        marks = ",".join("?" * len(ids)) or "NULL"
        put("outreach_contacts.json", rows(
            f"SELECT * FROM outreach_contacts WHERE account_id IN ({marks})", ids))
        put("outreach_actions.json", rows(
            f"SELECT * FROM outreach_actions WHERE account_id IN ({marks})", ids))
        put("offers_added_by_hand.json", rows(
            "SELECT * FROM jobs WHERE added_by = ?", (user.id,)))
        put("settings_and_cursors.json", rows(
            "SELECT key, value FROM state WHERE key LIKE ?", (f"user:{user.id}:%",)))
        gmail = rows("SELECT address, connected_at FROM user_gmail WHERE user_id = ?",
                     (user.id,))
        put("gmail.json", gmail[0] if gmail else None)
        imap = rows("SELECT host, port, username, connected_at FROM user_imap "
                    "WHERE user_id = ?", (user.id,))
        put("imap.json", imap[0] if imap else None)
        folder = Path(letters_dir) / str(user.id)
        if folder.is_dir():
            for path in sorted(folder.glob("*.md")):
                archive.write(path, f"files/{path.name}")
    return out.getvalue()


async def export_handler(request):
    user = current_user(request)
    data = await asyncio.to_thread(build_export, _db(request), user,
                                   _letters(request))
    day = datetime.now(timezone.utc).date().isoformat()
    logger.info("account %s exported its data", user.id)
    return web.Response(body=data, headers={
        "Content-Type": "application/zip",
        "Content-Disposition": f'attachment; filename="job-hunter-{day}.zip"',
        "Cache-Control": "no-store"})


# --- deletion ------------------------------------------------------------------

def _last_admin(db, user) -> bool:
    if not user.is_admin:
        return False
    others = [u for u in UserRepository(db).list_active()
              if u.is_admin and u.id != user.id]
    return not others


def erase(db, user_id: int, letters_dir: str) -> None:
    """Everything of the account that the cascade does not reach."""
    with db._conn() as conn:
        conn.execute("DELETE FROM jobs WHERE added_by = ?", (user_id,))
        conn.execute("DELETE FROM state WHERE key LIKE ?", (f"user:{user_id}:%",))
        conn.execute("DELETE FROM application_events WHERE user_id = ?", (user_id,))
    shutil.rmtree(Path(letters_dir) / str(user_id), ignore_errors=True)
    UserRepository(db).delete(user_id)


async def delete_handler(request):
    user = current_user(request)
    body = await _body(request)
    db = _db(request)
    if user.id == OWNER_USER_ID:
        return web.json_response(
            {"error": tr("Account no. 1 cannot be deleted.")}, status=409)
    if _last_admin(db, user):
        return web.json_response(
            {"error": tr("You are the last administrator: name another one first.")},
            status=409)
    word = str(body.get("confirm", "")).strip().upper()
    if word not in DELETE_WORD.values():
        return web.json_response(
            {"error": tr("Type the confirmation word to delete.")}, status=400)
    users = UserRepository(db)
    if await asyncio.to_thread(users.verify, user.email,
                               str(body.get("password", ""))) is None:
        return web.json_response(
            {"error": tr("The current password is wrong.")}, status=403)
    app = request.app.get(GMAIL_APP)
    if app is not None:
        await gmail_accounts.revoke(
            gmail_accounts.GmailAccounts(db, app).delete(user.id))
    await asyncio.to_thread(erase, db, user.id, _letters(request))
    logger.warning("account %s deleted itself", user.id)
    response = web.json_response({"ok": True})
    clear_session_cookie(response)
    return response


# --- Gmail ---------------------------------------------------------------------

GMAIL_STATE_TTL = timedelta(minutes=15)


async def gmail_connect(request):
    app = request.app.get(GMAIL_APP)
    if app is None:
        raise web.HTTPFound("/board/account?gmail=unavailable")
    user = current_user(request)
    state = OneTimeTokens(_db(request)).issue("gmail", user_id=user.id,
                                              ttl=GMAIL_STATE_TTL)
    raise web.HTTPFound(app.consent_url(
        _origin(request) + gmail_accounts.CALLBACK_PATH, state))


async def gmail_callback(request):
    """Google's return. The state must be this account's, used once."""
    app = request.app.get(GMAIL_APP)
    user = current_user(request)
    if app is None:
        raise web.HTTPFound("/board/account?gmail=unavailable")
    row = OneTimeTokens(_db(request)).consume(request.query.get("state", ""), "gmail")
    if row is None or row["user_id"] != user.id:
        raise web.HTTPFound("/board/account?gmail=expired")
    if "code" not in request.query:
        raise web.HTTPFound("/board/account?gmail=refused")
    try:
        token, address = await gmail_accounts.exchange_code(
            app, request.query["code"], _origin(request) + gmail_accounts.CALLBACK_PATH)
    except Exception as e:
        logger.warning("Gmail connection failed for account %s: %s", user.id, e)
        raise web.HTTPFound("/board/account?gmail=failed")
    gmail_accounts.GmailAccounts(_db(request), app).save(user.id, address, token)
    logger.info("account %s connected its mailbox", user.id)
    raise web.HTTPFound("/board/account?gmail=connected")


async def gmail_disconnect(request):
    app = request.app.get(GMAIL_APP)
    if app is None:
        raise web.HTTPNotFound()
    user = current_user(request)
    await gmail_accounts.revoke(
        gmail_accounts.GmailAccounts(_db(request), app).delete(user.id))
    return web.json_response({"ok": True})


# --- Any mailbox (IMAP) -------------------------------------------------------

def _imap_state(request, user) -> dict:
    cipher = request.app.get(IMAP_CIPHER)
    if cipher is None:
        return {"available": False, "microsoft": False, "connection": None}
    return {"available": True,
            "microsoft": request.app.get(MICROSOFT_APP) is not None,
            "connection": imap_mail.ImapAccounts(_db(request), cipher).get(user.id)}


async def microsoft_connect(request):
    app, cipher = request.app.get(MICROSOFT_APP), request.app.get(IMAP_CIPHER)
    if app is None or cipher is None:
        raise web.HTTPFound("/board/account?mail=unavailable")
    # The OAuth state is a one-time link like Gmail's, under the same purpose.
    state = OneTimeTokens(_db(request)).issue("gmail", user_id=current_user(request).id,
                                              ttl=GMAIL_STATE_TTL)
    raise web.HTTPFound(app.consent_url(_origin(request) + microsoft.CALLBACK_PATH, state))


async def microsoft_callback(request):
    """Microsoft's return: the box is kept as an IMAP box signing in with
    the refresh token."""
    app, cipher = request.app.get(MICROSOFT_APP), request.app.get(IMAP_CIPHER)
    user = current_user(request)
    if app is None or cipher is None:
        raise web.HTTPFound("/board/account?mail=unavailable")
    row = OneTimeTokens(_db(request)).consume(request.query.get("state", ""), "gmail")
    if row is None or row["user_id"] != user.id:
        raise web.HTTPFound("/board/account?mail=expired")
    if "code" not in request.query:
        raise web.HTTPFound("/board/account?mail=refused")
    try:
        token, address = await microsoft.exchange_code(
            app, request.query["code"], _origin(request) + microsoft.CALLBACK_PATH)
    except Exception as e:
        logger.warning("Microsoft connection failed for account %s: %s", user.id, e)
        raise web.HTTPFound("/board/account?mail=failed")
    imap_mail.ImapAccounts(_db(request), cipher).save(
        user.id, host=microsoft.IMAP_HOST, port=993, username=address,
        password=token, auth="microsoft")
    logger.info("account %s connected its Microsoft mailbox", user.id)
    raise web.HTTPFound("/board/account?mail=connected")


async def imap_guess(request):
    """The usual server for an address, to fill the form in."""
    return web.json_response(imap_mail.provider_of(request.query.get("address", "")))


async def imap_connect(request):
    """Tries the login once, and keeps the box only if it answered."""
    cipher = request.app.get(IMAP_CIPHER)
    if cipher is None:
        raise web.HTTPNotFound()
    user = current_user(request)
    body = await _body(request)
    username = str(body.get("username", "")).strip()
    password = str(body.get("password", "")).replace(" ", "")
    host = str(body.get("host", "")).strip().lower() or imap_mail.guess_host(username)
    try:
        port = int(body.get("port") or 993)
    except (TypeError, ValueError):
        port = 0
    if not (username and password and host) or not 0 < port < 65536 or len(host) > 253:
        return web.json_response(
            {"error": tr("Fill in the address, the server and the application password.")},
            status=400)
    client = imap_mail.ImapClient(host, port, username, password, timeout=15)
    try:
        await asyncio.to_thread(client.check)
    except imap_mail.GmailUnavailable as e:
        logger.info("IMAP connection refused for account %s: %s", user.id, e)
        refused = e.status == imap_mail.REFUSED
        return web.json_response({"error": tr(
            "The server refused this login: check the application password."
            if refused else "The server did not answer: check its name and port.")},
            status=400)
    imap_mail.ImapAccounts(_db(request), cipher).save(
        user.id, host=host, port=port, username=username, password=password)
    logger.info("account %s connected an IMAP mailbox", user.id)
    return web.json_response({"ok": True, "host": host})


async def imap_disconnect(request):
    cipher = request.app.get(IMAP_CIPHER)
    if cipher is None:
        raise web.HTTPNotFound()
    imap_mail.ImapAccounts(_db(request), cipher).delete(current_user(request).id)
    return web.json_response({"ok": True})


def add_routes(app: web.Application, *, gmail_app=None, imap_cipher=None,
               microsoft_app=None, public_origin: str | None = None) -> None:
    if gmail_app is not None:
        app[GMAIL_APP] = gmail_app
    if imap_cipher is not None:
        app[IMAP_CIPHER] = imap_cipher
    if microsoft_app is not None:
        app[MICROSOFT_APP] = microsoft_app
    if public_origin:
        app[PUBLIC_ORIGIN] = public_origin
    app.router.add_get("/board/account", page)
    app.router.add_get("/board/account.js", script)
    app.router.add_get("/board/api/account", account_handler)
    app.router.add_post("/board/api/account/password", password_handler)
    app.router.add_post("/board/api/account/verify-email", verify_email_handler)
    app.router.add_get("/board/api/account/export", export_handler)
    app.router.add_post("/board/api/account/delete", delete_handler)
    app.router.add_get("/board/account/gmail/connect", gmail_connect)
    app.router.add_get(gmail_accounts.CALLBACK_PATH, gmail_callback)
    app.router.add_post("/board/api/account/gmail/disconnect", gmail_disconnect)
    app.router.add_get("/board/api/account/imap/guess", imap_guess)
    app.router.add_post("/board/api/account/imap/connect", imap_connect)
    app.router.add_post("/board/api/account/imap/disconnect", imap_disconnect)
    app.router.add_get("/board/account/microsoft/connect", microsoft_connect)
    app.router.add_get(microsoft.CALLBACK_PATH, microsoft_callback)
