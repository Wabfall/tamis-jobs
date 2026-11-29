"""The interface language on the web side.

Which language a request reads, in this order:
1. the account's choice (`users.language`) — the viewer's, not the account
   being viewed under impersonation: an admin keeps their own language;
2. the `lang` cookie, set by the switch on the sign-in pages;
3. the browser's `Accept-Language`;
4. `DEFAULT_LANGUAGE`.

Pages are translated on the server: the HTML files carry `{{English text}}`
markers, replaced by the translation (escaped) before the page leaves. The
scripts read their strings from `/board/i18n.js`, which holds the runtime
(`runtime.js`) and the catalog of the request's language.
"""
from __future__ import annotations

import contextvars
import html
import json
import re
from functools import lru_cache
from pathlib import Path

from aiohttp import web

from src.i18n import (DEFAULT_LANGUAGE, LANGUAGE_NAMES, LANGUAGES, catalog,
                      gettext, negotiate, normalise)

LANG_COOKIE = "lang"
_MARKER = re.compile(r"\{\{([^{}<>]+?)\}\}")
_HTML_LANG = re.compile(r'<html lang="[a-z]+"')
_RUNTIME = Path(__file__).parent / "runtime.js"


def request_language(request) -> str:
    viewer = request.get("impersonator") or request.get("user")
    chosen = normalise(getattr(viewer, "language", None))
    if chosen:
        return chosen
    return (normalise(request.cookies.get(LANG_COOKIE))
            or negotiate(request.headers.get("Accept-Language")))


def t(request, msgid: str, **params) -> str:
    return gettext(request_language(request), msgid, **params)


# The language of the request being handled, for helpers that do not receive
# the request (validation functions raising `HTTPBadRequest`). Set by
# `language_middleware`; None outside a request, which reads as the default
# language.
_CURRENT = contextvars.ContextVar("language", default=None)


def tr(msgid: str, **params) -> str:
    """`msgid` in the language of the request being handled."""
    return gettext(_CURRENT.get(), msgid, **params)


@web.middleware
async def language_middleware(request, handler):
    """Binds the request's language for `tr`. Placed after the
    authentication middleware: the account's choice needs `request["user"]`."""
    token = _CURRENT.set(request_language(request))
    try:
        return await handler(request)
    finally:
        _CURRENT.reset(token)


@lru_cache(maxsize=64)
def _rendered(path: str, mtime: float, language: str) -> str:
    source = Path(path).read_text(encoding="utf-8")
    source = _HTML_LANG.sub(f'<html lang="{language}"', source, count=1)
    return _MARKER.sub(
        lambda m: html.escape(gettext(language, m.group(1).strip())), source)


def render_page(path: Path, language: str) -> str:
    return _rendered(str(path), path.stat().st_mtime, language)


def page(request, path: Path) -> web.Response:
    """An HTML page from `static`, in the request's language."""
    language = request_language(request)
    return web.Response(
        text=render_page(path, language), content_type="text/html",
        charset="utf-8",
        headers={"Cache-Control": "no-cache", "Content-Language": language,
                 "Vary": "Cookie, Accept-Language"})


@lru_cache(maxsize=len(LANGUAGES))
def _script(language: str, mtime: float) -> str:
    state = {"lang": language, "languages": LANGUAGE_NAMES,
             "messages": catalog(language)}
    return ("window.I18N = " + json.dumps(state, ensure_ascii=False) + ";\n"
            + _RUNTIME.read_text(encoding="utf-8"))


async def script_handler(request):
    language = request_language(request)
    return web.Response(
        text=_script(language, _RUNTIME.stat().st_mtime),
        content_type="application/javascript", charset="utf-8",
        headers={"Cache-Control": "no-cache",
                 "Vary": "Cookie, Accept-Language"})


def set_language_cookie(response: web.StreamResponse, language: str) -> None:
    response.set_cookie(LANG_COOKIE, language, max_age=365 * 24 * 3600,
                        path="/board", samesite="Lax", httponly=False)


async def choose_handler(request):
    """`GET /board/language/{lang}`: the switch of the signed-out pages.

    Sets the cookie and goes back where the visitor came from. A signed-in
    visitor uses `PUT /board/api/me/language` instead, which also records
    the choice on the account for Telegram.
    """
    language = normalise(request.match_info["lang"]) or DEFAULT_LANGUAGE
    target = request.query.get("next") or "/board/login"
    if (not target.startswith("/board") or target.startswith("//")
            or "\\" in target):
        target = "/board/login"
    response = web.HTTPSeeOther(target)
    set_language_cookie(response, language)
    raise response


def add_routes(app: web.Application) -> None:
    app.router.add_get("/board/i18n.js", script_handler)
    app.router.add_get("/board/language/{lang}", choose_handler)
