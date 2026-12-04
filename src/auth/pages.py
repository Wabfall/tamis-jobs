"""The board's authentication pages and forms."""
import asyncio
import logging
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode

from aiohttp import web

from src.auth import emails
from src.auth.limiter import LoginLimiter
from src.auth.middleware import SESSIONS
from src.auth.passwords import MIN_PASSWORD_LENGTH
from src.auth.sessions import (SESSION_COOKIE, SessionStore,
                               clear_session_cookie, set_session_cookie)
from src.auth.tokens import OneTimeTokens
from src.i18n.web import page as i18n_page
from src.users import UserRepository, normalise_email

logger = logging.getLogger(__name__)


USERS = web.AppKey("users", UserRepository)
TOKENS = web.AppKey("one_time_tokens", OneTimeTokens)
LIMITER = web.AppKey("login_limiter", LoginLimiter)

STATIC = Path(__file__).parent / "static"
DEFAULT_NEXT = "/board"
# A new account starts with the guided questionnaire, not the full form.
AFTER_INVITATION = "/board/start"


def safe_next(value: str | None) -> str:
    """A path inside the board, never an open redirect."""
    if (not value or not value.startswith("/board") or value.startswith("//")
            or "\\" in value):
        return DEFAULT_NEXT
    return value


def client_ip(request) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[-1].strip()
    return request.remote or ""


def _see_other(location: str) -> web.Response:
    return web.Response(status=303, headers={"Location": location})


def _login_url(error: str, target: str) -> str:
    return "/board/login?" + urlencode({"error": error, "next": target})


def _static(name: str, content_type: str):
    async def handler(request):
        return web.FileResponse(STATIC / name,
                                headers={"Content-Type": content_type})
    return handler


def _signed_in(response: web.Response, request, user_id: int) -> web.Response:
    set_session_cookie(response, request.app[SESSIONS].create(user_id))
    request.app[USERS].touch_login(user_id)
    return response


async def login_page(request):
    if request.get("user") is not None:
        raise web.HTTPFound(safe_next(request.query.get("next")))
    return i18n_page(request, STATIC / "login.html")


async def login_submit(request):
    form = await request.post()
    email = normalise_email(str(form.get("email", "")))
    password = str(form.get("password", ""))
    target = safe_next(str(form.get("next", "")))
    ip = client_ip(request)
    limiter = request.app[LIMITER]
    if limiter.blocked(ip, email):
        return _see_other(_login_url("throttled", target))
    user = await asyncio.to_thread(request.app[USERS].verify, email, password)
    if user is None:
        limiter.failure(ip, email)
        return _see_other(_login_url("invalid", target))
    limiter.success(email)
    return _signed_in(_see_other(target), request, user.id)


async def logout(request):
    request.app[SESSIONS].revoke(request.cookies.get(SESSION_COOKIE, ""))
    response = _see_other("/board/login")
    clear_session_cookie(response)
    return response


def _password_error(form) -> str | None:
    password = str(form.get("password", ""))
    if len(password) < MIN_PASSWORD_LENGTH:
        return "short"
    if password != str(form.get("password2", "")):
        return "mismatch"
    return None


async def invitation_page(request):
    if request.app[TOKENS].peek(request.match_info["token"], "invite") is None:
        raise web.HTTPFound("/board/login?error=expired")
    return i18n_page(request, STATIC / "invitation.html")


async def invitation_submit(request):
    token = request.match_info["token"]
    tokens, users = request.app[TOKENS], request.app[USERS]
    row = tokens.peek(token, "invite")
    if row is None:
        return _see_other("/board/login?error=expired")
    form = await request.post()
    name = str(form.get("display_name", "")).strip()
    error = None if name else "name"
    error = error or _password_error(form)
    if error:
        return _see_other(f"/board/invitation/{token}?error={error}")
    if users.get_by_email(row["email"]) is not None:
        return _see_other("/board/login?error=exists")
    if tokens.consume(token, "invite") is None:
        return _see_other("/board/login?error=expired")
    try:
        user = await asyncio.to_thread(users.create, row["email"], name,
                                       str(form["password"]))
    except ValueError:
        return _see_other("/board/login?error=exists")
    # The invitation may have travelled by any channel: the address still
    # has to prove it receives mail.
    await emails.send_verification(request.app, tokens, user,
                                   emails.link_base(request))
    return _signed_in(_see_other(AFTER_INVITATION), request, user.id)


async def reset_page(request):
    if request.app[TOKENS].peek(request.match_info["token"], "reset") is None:
        raise web.HTTPFound("/board/login?error=expired")
    return i18n_page(request, STATIC / "reset.html")


async def reset_submit(request):
    token = request.match_info["token"]
    tokens = request.app[TOKENS]
    if tokens.peek(token, "reset") is None:
        return _see_other("/board/login?error=expired")
    form = await request.post()
    error = _password_error(form)
    if error:
        return _see_other(f"/board/reset/{token}?error={error}")
    row = tokens.consume(token, "reset")
    if row is None:
        return _see_other("/board/login?error=expired")
    await asyncio.to_thread(request.app[USERS].set_password, row["user_id"],
                            str(form["password"]))
    request.app[SESSIONS].revoke_all(row["user_id"])
    return _see_other("/board/login?error=reset")


# How a reset link reaches its owner without the admin: an async callable
# `send(user, url, language) -> bool`, plugged by `main` onto the Telegram bot.
# Absent (a local board), the page says to ask the administrator.
RESET_SENDER = web.AppKey("reset_sender", object)
RESET_TTL = timedelta(hours=1)


async def forgot_page(request):
    return i18n_page(request, STATIC / "forgot.html")


async def forgot_submit(request):
    """Sends a reset link to the account's address by email when outgoing
    mail is configured, otherwise to its Telegram if linked.

    The answer is the same whatever happens — unknown address, inactive
    account, no channel, sending failed: the page must not tell a stranger
    which addresses have an account. The limiter, shared with sign-in,
    keeps the page from becoming a way to flood someone's inbox.
    """
    form = await request.post()
    email = normalise_email(str(form.get("email", "")))
    ip = client_ip(request)
    limiter = request.app[LIMITER]
    if limiter.blocked(ip, email):
        return _see_other("/board/login?error=throttled")
    limiter.failure(ip, email)
    user = request.app[USERS].get_by_email(email) if email else None
    if user is None or not user.is_active:
        return _see_other("/board/login?error=sent")
    mailer = emails.mailer_of(request.app)
    sender = request.app.get(RESET_SENDER)
    if mailer is None and (sender is None or not user.telegram_chat_id):
        return _see_other("/board/login?error=sent")
    token = request.app[TOKENS].issue("reset", email=user.email,
                                      user_id=user.id, ttl=RESET_TTL)
    url = f"{emails.link_base(request)}/board/reset/{token}"
    try:
        if mailer is not None:
            subject, body = emails.reset_message(user, url)
            await mailer.send(user.email, subject, body)
            logger.info("reset link emailed to account %s", user.id)
        else:
            await sender(user, url)
            logger.info("reset link sent on Telegram to account %s", user.id)
    except Exception as e:
        logger.warning("reset link not sent to account %s: %s", user.id, e)
    return _see_other("/board/login?error=sent")


async def verify_page(request):
    """Opens a confirmation link: the account receives mail at its address.

    Works signed in or not — the link is the proof. The address must still be
    the account's: a link sent before a change confirms nothing.
    """
    row = request.app[TOKENS].consume(request.match_info["token"], "verify")
    if row is None:
        raise web.HTTPFound("/board/login?error=expired")
    confirmed = await asyncio.to_thread(
        request.app[USERS].mark_email_verified, row["user_id"], row["email"] or "")
    if not confirmed:
        raise web.HTTPFound("/board/login?error=expired")
    logger.info("email confirmed for account %s", row["user_id"])
    if request.get("user") is not None:
        raise web.HTTPFound("/board/account?email=verified")
    raise web.HTTPFound("/board/login?error=verified")


def add_routes(app: web.Application, db) -> None:
    app[SESSIONS] = SessionStore(db)
    app[USERS] = UserRepository(db)
    app[TOKENS] = OneTimeTokens(db)
    app[LIMITER] = LoginLimiter()
    app.router.add_get("/board/login", login_page)
    app.router.add_post("/board/login", login_submit)
    app.router.add_post("/board/logout", logout)
    app.router.add_get("/board/invitation/{token}", invitation_page)
    app.router.add_post("/board/invitation/{token}", invitation_submit)
    app.router.add_get("/board/forgot", forgot_page)
    app.router.add_post("/board/forgot", forgot_submit)
    app.router.add_get("/board/reset/{token}", reset_page)
    app.router.add_post("/board/reset/{token}", reset_submit)
    app.router.add_get("/board/verify/{token}", verify_page)
    app.router.add_get("/board/auth/auth.js",
                       _static("auth.js", "application/javascript; charset=utf-8"))
    app.router.add_get("/board/auth/auth.css",
                       _static("auth.css", "text/css; charset=utf-8"))
