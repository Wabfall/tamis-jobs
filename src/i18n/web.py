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
import hashlib
import html
import json
import os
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


# The board's own scripts and stylesheets, versioned in each page so the
# browser keeps them without asking again (`api.revalidate_files`). Changing
# pages used to cost one round trip per file, and the fonts and the side menu
# arrived after the first paint: the page showed unstyled, then jumped.
# `i18n.js` follows the reader's language: its URL carries it.
_ASSET = re.compile(r'((?:href|src)="/board/(?!i18n\.js)[\w./-]+\.(?:css|js|png))"')
_I18N_SCRIPT = 'src="/board/i18n.js"'
_STATIC_DIRS = (Path(__file__).resolve().parents[1] / "desk" / "static",
                Path(__file__).resolve().parents[1] / "auth" / "static",
                Path(__file__).resolve().parent)
# Before the stylesheets: the reader's pinned theme (else a light flash on
# every page in dark mode) and the fonts the first paint needs.
_EARLY = (
    '<script>try{var t=localStorage.getItem("tj-theme");'
    'if(t==="dark"||t==="light")document.documentElement.setAttribute("data-theme",t)}'
    'catch(e){}</script>'
    + "".join(f'<link rel="preload" href="/board/{font}" as="font" type="font/woff2" crossorigin>'
              for font in ("InterVariable.woff2", "SpaceGrotesk.woff2")))
_CHARSET = re.compile(r'<meta charset="utf-8">', re.IGNORECASE)


def asset_version() -> str:
    """A short fingerprint of the static files: it changes with a deploy."""
    digest = hashlib.sha1()
    for folder in _STATIC_DIRS:
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            if entry.is_file():
                stat = entry.stat()
                digest.update(f"{entry.name}:{stat.st_mtime_ns}:{stat.st_size};".encode())
    return digest.hexdigest()[:10]


@lru_cache(maxsize=64)
def _rendered(path: str, mtime: float, language: str, version: str = "") -> str:
    source = Path(path).read_text(encoding="utf-8")
    source = _HTML_LANG.sub(f'<html lang="{language}"', source, count=1)
    if version:
        source = _ASSET.sub(lambda m: f'{m.group(1)}?v={version}"', source)
        source = source.replace(
            _I18N_SCRIPT, f'src="/board/i18n.js?lang={language}&amp;v={version}"')
        if "stylesheet" in source:
            source = _CHARSET.sub(lambda m: m.group(0) + _EARLY, source, count=1)
    return _MARKER.sub(
        lambda m: html.escape(gettext(language, m.group(1).strip())), source)


def render_page(path: Path, language: str) -> str:
    return _rendered(str(path), path.stat().st_mtime, language, asset_version())


def page(request, path: Path) -> web.Response:
    """An HTML page from `static`, in the request's language.

    The page also says whose it is (`tj-who`): the scripts keep the last data
    they read per account (`TJCache` in runtime.js), and "view as" or another
    sign-in in the same tab must never show the previous account's.
    """
    language = request_language(request)
    text = render_page(path, language)
    user, viewer = request.get("user"), request.get("impersonator")
    if user is not None:
        who = f"{user.id}" + (f"-as-{viewer.id}" if viewer is not None else "")
        text = text.replace("<head>", f'<head><meta name="tj-who" content="{who}">', 1)
    return web.Response(
        text=text, content_type="text/html",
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
    asked = request.query.get("lang", "")
    if asked in LANGUAGES and request.query.get("v"):
        # The page named the language and the version: the URL says it all.
        return web.Response(
            text=_script(asked, _RUNTIME.stat().st_mtime),
            content_type="application/javascript", charset="utf-8",
            headers={"Cache-Control": "public, max-age=31536000, immutable"})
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
