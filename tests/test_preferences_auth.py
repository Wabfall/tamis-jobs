"""The form behind batch 1's real middleware.

The spec: the invitee chooses their password, then "lands on
/board/preferences". They arrive with a fresh session and no saved preferences;
the page and the API must answer them. Without a session, both stay closed.
"""
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src.auth.middleware import auth_middleware
from src.auth.sessions import SESSION_COOKIE, SessionStore
from src.database import Database
from src.desk.api import add_routes
from src.user_prefs import UserPreferences, to_dict
from src.users import UserRepository


@pytest.fixture
async def guarded(tmp_path):
    db = Database(str(tmp_path / "auth.db"))
    app = web.Application(middlewares=[auth_middleware])
    add_routes(app, db)
    async with TestClient(TestServer(app)) as client:
        yield client, db


async def test_a_freshly_invited_user_lands_on_a_usable_form(guarded):
    client, db = guarded
    invite = UserRepository(db).create("invite@example.fr", "Invitée",
                                       "un mot de passe assez long")
    # The cookie is set by hand: it is `Secure`, and the test client speaks
    # http, so its jar would not send it back.
    cookie = {"Cookie": f"{SESSION_COOKIE}={SessionStore(db).create(invite.id)}"}

    page = await client.get("/board/preferences", headers=cookie)
    api = await client.get("/board/api/preferences", headers=cookie)

    assert page.status == 200
    assert api.status == 200
    body = await api.json()
    assert body["updated_at"] is None
    assert body["preferences"] == to_dict(UserPreferences())


async def test_without_a_session_the_page_sends_to_login(guarded):
    client, _ = guarded

    resp = await client.get("/board/preferences", allow_redirects=False)

    assert resp.status == 302
    assert resp.headers["Location"].startswith("/board/login")


@pytest.mark.parametrize("path", ["/board/api/preferences",
                                  "/board/api/places?q=nantes"])
async def test_without_a_session_the_api_answers_401(guarded, path):
    client, _ = guarded

    resp = await client.get(path)

    assert resp.status == 401


async def test_a_write_from_another_origin_is_refused(guarded):
    client, db = guarded
    user = UserRepository(db).create("alice@example.fr", "Alice",
                                     "un mot de passe assez long")
    headers = {"Cookie": f"{SESSION_COOKIE}={SessionStore(db).create(user.id)}",
               "Origin": "https://ailleurs.example"}

    resp = await client.put("/board/api/preferences", json=to_dict(UserPreferences()),
                            headers=headers)

    assert resp.status == 403
