"""The login form that replaces the proxy's Basic Auth."""
from datetime import timedelta

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src.auth.middleware import SESSIONS, auth_middleware
from src.auth.pages import add_routes
from src.auth.sessions import SESSION_COOKIE
from src.auth.tokens import OneTimeTokens
from src.database import Database
from src.users import UserRepository
from tests.user_fixtures import PASSWORD, make_user


async def board(request):
    return web.Response(text="board")


@pytest.fixture
async def site(tmp_path):
    db = Database(str(tmp_path / "pages.db"))
    app = web.Application(middlewares=[auth_middleware])
    add_routes(app, db)
    app.router.add_get("/board", board)
    app.router.add_get("/board/preferences", board)
    app.router.add_get("/board/start", board)
    async with TestClient(TestServer(app)) as client:
        origin = f"http://{client.server.host}:{client.server.port}"
        yield client, db, app, origin


async def login(client, origin, email, password, next_="/board"):
    return await client.post(
        "/board/login", data={"email": email, "password": password,
                               "next": next_},
        headers={"Origin": origin, "X-Forwarded-For": "10.0.0.1"},
        allow_redirects=False)


async def test_login_page_and_successful_login(site):
    client, db, _, origin = site
    user = make_user(db, "a@exemple.fr", "A")
    page = await client.get("/board/login")
    response = await login(client, origin, "A@exemple.fr", PASSWORD)
    assert page.status == 200 and 'name="password"' in await page.text()
    assert response.status == 303 and response.headers["Location"] == "/board"
    assert "HttpOnly" in response.headers["Set-Cookie"]
    assert UserRepository(db).get(user.id).last_login_at is not None


@pytest.mark.parametrize("next_", ["https://evil.example/", "//evil.example/",
                                    "/outside"])
async def test_login_refuses_external_or_non_board_redirections(site, next_):
    client, db, _, origin = site
    make_user(db, "a@exemple.fr", "A")
    response = await login(client, origin, "a@exemple.fr", PASSWORD, next_)
    assert response.headers["Location"] == "/board"


async def test_logout_revokes_the_session(site):
    client, db, app, origin = site
    token = app[SESSIONS].create(make_user(db).id)
    response = await client.post(
        "/board/logout", headers={"Cookie": f"{SESSION_COOKIE}={token}",
                                   "Origin": origin}, allow_redirects=False)
    assert response.status == 303 and "Max-Age=0" in response.headers["Set-Cookie"]
    assert app[SESSIONS].resolve(token) is None


async def test_logout_works_under_impersonation_too(site):
    """The sidebar's sign-out button must not answer 403 to an admin viewing
    as someone else: it only ends the session in use."""
    client, db, app, origin = site
    admin = make_user(db, "admin@exemple.fr", "Admin")
    UserRepository(db).set_admin(admin.id, True)
    member = make_user(db, "membre@exemple.fr", "Membre")
    token = app[SESSIONS].create(member.id, impersonator_id=admin.id)
    response = await client.post(
        "/board/logout", headers={"Cookie": f"{SESSION_COOKIE}={token}",
                                   "Origin": origin}, allow_redirects=False)
    assert response.status == 303
    assert response.headers["Location"] == "/board/login"
    assert app[SESSIONS].resolve(token) is None


async def test_logout_still_wants_our_origin(site):
    client, db, app, _ = site
    token = app[SESSIONS].create(make_user(db).id)
    response = await client.post(
        "/board/logout", headers={"Cookie": f"{SESSION_COOKIE}={token}",
                                   "Origin": "https://evil.example"},
        allow_redirects=False)
    assert response.status == 403
    assert app[SESSIONS].resolve(token) is not None


async def test_invitation_creates_a_session_and_reset_revokes_old_sessions(site):
    client, db, app, origin = site
    invite = OneTimeTokens(db).issue("invite", email="new@exemple.fr",
                                     created_by=1, ttl=timedelta(days=7))
    created = await client.post(
        f"/board/invitation/{invite}",
        data={"display_name": "Nouveau", "password": PASSWORD,
              "password2": PASSWORD}, headers={"Origin": origin},
        allow_redirects=False)
    user = UserRepository(db).get_by_email("new@exemple.fr")
    old = app[SESSIONS].create(user.id)
    reset = OneTimeTokens(db).issue("reset", user_id=user.id, created_by=1,
                                    ttl=timedelta(days=1))
    changed = await client.post(
        f"/board/reset/{reset}",
        data={"password": "un nouveau mot de passe solide",
              "password2": "un nouveau mot de passe solide"},
        headers={"Origin": origin}, allow_redirects=False)
    assert created.headers["Location"] == "/board/start"
    assert changed.headers["Location"] == "/board/login?error=reset"
    assert app[SESSIONS].resolve(old) is None
