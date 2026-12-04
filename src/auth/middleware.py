"""The middleware that says who is speaking, and refuses what must not pass.

For each request, in this order:
1. a write whose Origin is not our host: 403 (CSRF, on top of
   SameSite=Lax) — public paths included;
2. the cookie's session is resolved: `request["user"]` and
   `request["impersonator"]` are set, to None if there is none;
3. public path: let through;
4. no session: 401 JSON for an API, 302 to /board/login for a page;
5. a write under impersonation: 403, except the IMPERSONATION_EXEMPT paths.

Adaptation for batch 3: if `SESSIONS` is not set on the application, the
middleware builds a `SessionStore` from `app[DB]`. That allows using it in
tests and in applications that do not have batch 1's `build_web_app` yet,
without duplicating the session logic.
"""
from urllib.parse import quote, urlparse

from aiohttp import web

from src.auth.sessions import SESSION_COOKIE, SessionStore
from src.desk.api import DB
from src.i18n.web import t

SESSIONS = web.AppKey("sessions", SessionStore)

PUBLIC_PATHS = frozenset({"/board/login", "/board/forgot", "/board/i18n.js",
                          "/health", "/healthz",
                          # The installable app (UX phase 4): the browser
                          # fetches the manifest and its icons without the
                          # session cookie, and the worker serves the
                          # offline page to a signed-out window too. None
                          # of them holds account data.
                          "/board/manifest.webmanifest", "/board/sw.js",
                          "/board/offline", "/board/icon-192.png",
                          "/board/icon-512.png", "/board/icon-maskable-512.png",
                          "/board/apple-touch-icon.png", "/board/favicon-32.png",
                          # The fonts, for the sign-in pages: type, no data.
                          "/board/InterVariable.woff2", "/board/SpaceGrotesk.woff2",
                          "/board/JetBrainsMono.woff2"})
PUBLIC_PREFIXES = ("/board/invitation/", "/board/reset/", "/board/verify/",
                   "/board/auth/",
                   "/board/language/")
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# The writes allowed to an admin viewing "as": leaving it (batch 2's route,
# contract amendment), their own interface language, and signing out, which
# only ends the session in use. The Origin is checked first.
IMPERSONATION_EXEMPT = frozenset({"/board/api/admin/impersonation/exit",
                                  "/board/api/me/language",
                                  "/board/logout"})


def is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def is_api(path: str) -> bool:
    # Everything lives under /board (Caddy only routes /board*), APIs
    # included.
    return path.startswith("/board/api/")


def origin_matches(request) -> bool:
    origin = request.headers.get("Origin")
    if not origin or origin == "null":
        return False
    return urlparse(origin).netloc.lower() == request.host.lower()


def _deny(request, status: int, message: str) -> web.Response:
    if is_api(request.path):
        return web.json_response({"error": message}, status=status)
    return web.Response(status=status, text=message)


def _sessions(request):
    """The session store, from `app[SESSIONS]` or `app[DB]`."""
    if SESSIONS in request.app:
        return request.app[SESSIONS]
    return SessionStore(request.app[DB])


@web.middleware
async def auth_middleware(request, handler):
    path = request.path
    writing = request.method in WRITE_METHODS
    if writing and not origin_matches(request):
        return _deny(request, 403, t(request, "request origin refused"))

    resolved = _sessions(request).resolve(request.cookies.get(SESSION_COOKIE))
    user, impersonator = resolved if resolved else (None, None)
    request["user"] = user
    request["impersonator"] = impersonator

    if is_public(path):
        return await handler(request)
    if user is None:
        if is_api(path):
            return web.json_response(
                {"error": t(request, "authentication required")}, status=401)
        raise web.HTTPFound("/board/login?next=" + quote(request.path_qs, safe=""))
    if impersonator is not None and writing and path not in IMPERSONATION_EXEMPT:
        return _deny(request, 403,
                     t(request, "read-only: “view as” session"))
    return await handler(request)
