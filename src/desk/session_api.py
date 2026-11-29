# src/desk/session_api.py
"""The session as the pages see it: who I am, leaving an impersonation, and my
interface language.

`GET /board/api/me` serves the banner common to every page: who I am, the
impersonation, the language, and the state of my month's LLM budget (warning at
80 %, cap at 100 %). Leaving an impersonation is a write made under
impersonation: batch 1's middleware lets it through, it alone with the language
choice, after checking the Origin (contract amendment, point 4). The cookie
belongs to batch 1 (point 3).
"""
import logging
from pathlib import Path

from aiohttp import web

from src import admin_audit, budget, extensions
from src.auth.guards import current_user
from src.auth.sessions import (SESSION_COOKIE, SessionStore,
                               clear_session_cookie, set_session_cookie)
from src.database import Database
from src.i18n import normalise
from src.i18n.web import request_language, set_language_cookie, t
from src.users import UserRepository

logger = logging.getLogger(__name__)

EXIT_PATH = "/board/api/admin/impersonation/exit"
LANGUAGE_PATH = "/board/api/me/language"

SESSION_DB = web.AppKey("session_db", Database)
_STATIC = Path(__file__).parent / "static"


def _person(user) -> dict:
    return {"id": user.id, "display_name": user.display_name}


async def me_handler(request):
    user = current_user(request)
    impersonator = request.get("impersonator")
    return web.json_response({
        **_person(user),
        # The account shown, the one looked at under "view as": the sidebar
        # says whose space this is.
        "email": user.email,
        "is_admin": user.is_admin,
        "language": request_language(request),
        "impersonator": None if impersonator is None else _person(impersonator),
        "budget": budget.status(request.app[SESSION_DB], user).as_dict(),
        # What this instance has beyond the open-source core (`extensions`):
        # the pages show an element marked `data-feature` only when its
        # feature is listed here.
        "features": sorted(extensions.current().features),
    })


async def language_handler(request):
    """Record the interface language on the viewer's account.

    Under impersonation the viewer is the admin: the language is theirs, not
    the account's they are looking at, which is why the middleware lets this
    write through (`IMPERSONATION_EXEMPT`).
    """
    try:
        body = await request.json()
    except ValueError:
        body = None
    language = normalise((body or {}).get("language")
                         if isinstance(body, dict) else None)
    if language is None:
        return web.json_response(
            {"error": t(request, "unsupported language")}, status=400)
    viewer = request.get("impersonator") or current_user(request)
    UserRepository(request.app[SESSION_DB]).set_language(viewer.id, language)
    response = web.json_response({"language": language})
    set_language_cookie(response, language)
    return response


async def exit_handler(request):
    user = current_user(request)
    impersonator = request.get("impersonator")
    if impersonator is None:
        return web.json_response(
            {"error": t(request, "no “view as” session in progress")},
            status=409)

    db = request.app[SESSION_DB]
    sessions = SessionStore(db)
    # Never empty here: it is the cookie the middleware has just resolved.
    sessions.revoke(request.cookies.get(SESSION_COOKIE))
    admin_audit.log(db, actor_id=impersonator.id, action="impersonate_end",
                    target_id=user.id, target_email=user.email)
    logger.info("admin: %s leaves the account of %s", impersonator.email, user.email)

    if not (impersonator.is_active and impersonator.is_admin):
        # Removed or deactivated during the impersonation: the admin session
        # left on the way in no longer exists, and they are no longer entitled
        # to a new one.
        response = web.json_response({"redirect": "/board/login"})
        clear_session_cookie(response)
        return response

    response = web.json_response({"redirect": "/board/admin"})
    set_session_cookie(response, sessions.create(impersonator.id))
    return response


async def banner_script(request):
    # Type set by hand, like the board's other scripts: `mimetypes` reads the
    # Windows registry, which sometimes returns text/plain for .js.
    return web.FileResponse(
        _STATIC / "session-banner.js",
        headers={"Content-Type": "application/javascript; charset=utf-8"},
    )


def add_routes(app: web.Application, db: Database) -> None:
    app[SESSION_DB] = db
    app.router.add_get("/board/api/me", me_handler)
    app.router.add_post(EXIT_PATH, exit_handler)
    app.router.add_put(LANGUAGE_PATH, language_handler)
    app.router.add_get("/board/session-banner.js", banner_script)
