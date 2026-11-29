"""Telegram linking from /preferences (batch 5).

Three methods on a single path: GET tells the state, POST issues a
single-use link, DELETE unlinks. No SQL here, everything goes through
UserRepository and OneTimeTokens.
"""
from dataclasses import dataclass
from pathlib import Path

from aiohttp import web

from src.auth.guards import current_user
from src.auth.tokens import OneTimeTokens
from src.database import Database
from src.i18n.web import t
from src.telegram_link import issue_link
from src.users import UserRepository

_STATIC = Path(__file__).parent / "static"
LINK_PATH = "/board/api/telegram/link"
SCRIPT_PATH = "/board/preferences/telegram-link.js"


@dataclass
class TelegramLinkSettings:
    """Mutable: the bot's name is only known after getMe, so after the web
    server has started, and aiohttp forbids changing the state of an
    application already started. The object changes, not the application."""
    bot_username: str | None = None


TELEGRAM_DB = web.AppKey("telegram_db", Database)
TELEGRAM_LINK = web.AppKey("telegram_link", TelegramLinkSettings)


async def link_state(request):
    user = current_user(request)
    return web.json_response({"linked": bool(user.telegram_chat_id)})


async def link_create(request):
    user = current_user(request)
    settings = request.app[TELEGRAM_LINK]
    if not settings.bot_username:
        return web.json_response(
            {"error": t(request, "Telegram is not reached yet: try again in a minute.")},
            status=503)
    tokens = OneTimeTokens(request.app[TELEGRAM_DB])
    return web.json_response(issue_link(tokens, user, settings.bot_username))


async def link_delete(request):
    user = current_user(request)
    UserRepository(request.app[TELEGRAM_DB]).set_chat_id(user.id, None)
    return web.json_response({"linked": False})


async def script(request):
    # Type set by hand: `mimetypes` reads the Windows registry, which
    # sometimes returns text/plain for .js, and the browser then refuses the
    # script.
    return web.FileResponse(
        _STATIC / "telegram-link.js",
        headers={"Content-Type": "application/javascript; charset=utf-8"},
    )


def add_routes(app: web.Application, db: Database,
               settings: TelegramLinkSettings) -> None:
    app[TELEGRAM_DB] = db
    app[TELEGRAM_LINK] = settings
    app.router.add_get(LINK_PATH, link_state)
    app.router.add_post(LINK_PATH, link_create)
    app.router.add_delete(LINK_PATH, link_delete)
    app.router.add_get(SCRIPT_PATH, script)
