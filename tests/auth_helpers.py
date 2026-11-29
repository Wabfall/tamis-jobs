# tests/auth_helpers.py
"""Session helpers for batch 2's tests.

`make_user` comes from `tests.user_fixtures` (contract amendment of 2026-09-22,
point 12: a single toolbox of test accounts, batch 2 does not redefine a
competing one). This module only adds what is missing: sessions and a
middleware "to the contract".

We do not mount `auth_middleware`: the contract sets what it sets and what it
refuses, not how it finds its database. `contract_auth_middleware` replays that
behaviour — `request["user"]`, `request["impersonator"]`, 401 on /board/api/*,
redirect otherwise, 403 on a write without the right Origin, 403 on any write
under impersonation except the exit — with the real `SessionStore`. The tests
of `auth_middleware` itself remain batch 1's.
"""
from urllib.parse import urlparse

from aiohttp import web

from src.auth.sessions import SESSION_COOKIE, SessionStore
from tests.user_fixtures import make_user  # noqa: F401  (re-exported to the API tests)

WRITES = {"POST", "PUT", "PATCH", "DELETE"}
# The only writes batch 1 lets through under impersonation (amendment, point
# 4).
EXIT_PATH = "/board/api/admin/impersonation/exit"
# The viewer's own interface language: an admin keeps theirs while viewing.
LANGUAGE_PATH = "/board/api/me/language"


def login(db, user, *, impersonator=None) -> str:
    return SessionStore(db).create(
        user.id, impersonator_id=impersonator.id if impersonator else None)


def contract_auth_middleware(db):
    sessions = SessionStore(db)

    @web.middleware
    async def middleware(request, handler):
        token = request.cookies.get(SESSION_COOKIE)
        resolved = sessions.resolve(token) if token else None
        if resolved is None:
            if request.path.startswith("/board/api/"):
                return web.json_response({"error": "session requise"}, status=401)
            raise web.HTTPFound("/board/login")
        request["user"], request["impersonator"] = resolved
        if request.method in WRITES:
            origin = request.headers.get("Origin")
            if not origin or urlparse(origin).netloc != request.host:
                raise web.HTTPForbidden(text="origine refusee")
            if request["impersonator"] is not None and request.path not in (
                    EXIT_PATH, LANGUAGE_PATH):
                raise web.HTTPForbidden(text="lecture seule")
        return await handler(request)

    return middleware


def headers(client, token, *, origin=True) -> dict:
    """The cookie by hand: it is `Secure`, and the test client speaks http."""
    result = {"Cookie": f"{SESSION_COOKIE}={token}"}
    if origin:
        result["Origin"] = f"http://{client.host}:{client.port}"
    return result
