# tests/test_session_api.py
"""The session as seen by the pages: /board/api/me, and leaving a "view as"."""
import dataclasses
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src import admin_audit, extensions, llm_usage
from src.auth.middleware import IMPERSONATION_EXEMPT
from src.auth.sessions import SESSION_COOKIE, SessionStore
from src.database import Database
from src.desk.session_api import EXIT_PATH, LANGUAGE_PATH, add_routes
from src.users import UserRepository
from tests import auth_helpers
from tests.auth_helpers import contract_auth_middleware, headers, login, make_user


@pytest.fixture
async def env(tmp_path):
    db = Database(str(tmp_path / "session.db"))
    app = web.Application(middlewares=[contract_auth_middleware(db)])
    add_routes(app, db)
    admin = make_user(db, "admin@exemple.fr", "Admine", admin=True)
    member = make_user(db, "membre@exemple.fr", "Membre")
    async with TestClient(TestServer(app)) as client:
        yield SimpleNamespace(client=client, db=db, admin=admin, member=member)


def test_the_exit_path_is_the_one_the_middleware_lets_through():
    """Batch 1 exempts this exact path; a typo here would lock the admin inside
    someone else's session.

    Compared against batch 1's real `IMPERSONATION_EXEMPT`, and not only
    against the test copy (`contract_auth_middleware`): it is the one
    protecting production, not this batch's test middleware.
    """
    assert (EXIT_PATH == auth_helpers.EXIT_PATH
            == "/board/api/admin/impersonation/exit")
    assert EXIT_PATH in IMPERSONATION_EXEMPT


async def test_me_says_who_is_connected(env):
    resp = await env.client.get("/board/api/me", headers=headers(
        env.client, login(env.db, env.admin), origin=False))

    assert resp.status == 200
    me = await resp.json()
    assert me.pop("budget")["level"] == "ok"
    assert me == {"id": env.admin.id, "display_name": "Admine",
                  "email": env.admin.email,
                  "is_admin": True, "language": "fr", "impersonator": None,
                  "features": sorted(extensions.current().features)}


async def test_me_names_the_admin_behind_an_impersonation(env):
    token = login(env.db, env.member, impersonator=env.admin)

    me = await (await env.client.get(
        "/board/api/me", headers=headers(env.client, token, origin=False))).json()

    me.pop("budget")
    assert me == {"id": env.member.id, "display_name": "Membre", "is_admin": False,
                  "email": env.member.email,
                  "language": "fr", "impersonator": {"id": env.admin.id, "display_name": "Admine"},
                  "features": sorted(extensions.current().features)}



async def test_exit_gives_the_admin_a_fresh_session(env):
    token = login(env.db, env.member, impersonator=env.admin)

    resp = await env.client.post(EXIT_PATH, headers=headers(env.client, token))

    assert resp.status == 200
    assert (await resp.json()) == {"redirect": "/board/admin"}
    user, impersonator = SessionStore(env.db).resolve(
        resp.cookies[SESSION_COOKIE].value)
    assert (user.id, impersonator) == (env.admin.id, None)
    # The impersonation session is no longer useful: it must no longer be
    # usable.
    assert SessionStore(env.db).resolve(token) is None


async def test_exit_is_journaled(env):
    token = login(env.db, env.member, impersonator=env.admin)

    await env.client.post(EXIT_PATH, headers=headers(env.client, token))

    [entry] = admin_audit.recent(env.db)
    assert (entry["action"], entry["actor_id"], entry["target_id"]) == (
        "impersonate_end", env.admin.id, env.member.id)


async def test_exit_without_an_impersonation_is_a_conflict(env):
    resp = await env.client.post(
        EXIT_PATH, headers=headers(env.client, login(env.db, env.member)))

    assert resp.status == 409


async def test_an_admin_demoted_meanwhile_gets_no_session_back(env, monkeypatch):
    """If the admin lost their rights during the impersonation, the exit closes
    the session and sends back to login, without giving back an access they no
    longer have.

    `resolve` is wrapped rather than demoting the admin in the database: we do
    not know whether batch 1's `resolve` still returns a demoted impersonator,
    and this test is about how the exit reacts, not about it.
    """
    token = login(env.db, env.member, impersonator=env.admin)
    demoted = dataclasses.replace(env.admin, is_admin=False)
    real_resolve = SessionStore.resolve

    def resolve_demoted(self, t):
        found = real_resolve(self, t)
        return None if found is None else (found[0], demoted)

    monkeypatch.setattr(SessionStore, "resolve", resolve_demoted)

    resp = await env.client.post(EXIT_PATH, headers=headers(env.client, token))

    assert (await resp.json()) == {"redirect": "/board/login"}
    monkeypatch.undo()
    assert SessionStore(env.db).resolve(token) is None


async def test_the_banner_script_is_served_as_javascript(env):
    resp = await env.client.get("/board/session-banner.js", headers=headers(
        env.client, login(env.db, env.member), origin=False))

    assert resp.status == 200
    assert resp.headers["Content-Type"].startswith("application/javascript")
    source = await resp.text()
    # The script and the server must talk about the same paths.
    assert "/board/api/me" in source
    assert EXIT_PATH in source


async def test_me_gives_the_budget_of_the_month(env):
    llm_usage.record(env.db, user_id=env.member.id, purpose="refine",
                     input_tokens=1, output_tokens=1, cost_eur=1.7)

    me = await (await env.client.get("/board/api/me", headers=headers(
        env.client, login(env.db, env.member), origin=False))).json()

    assert me["budget"]["level"] == "warning"
    assert me["budget"]["spent_eur"] == pytest.approx(1.7)
    assert me["budget"]["budget_eur"] == pytest.approx(2.0)


def test_the_language_path_is_exempt_from_impersonation():
    assert LANGUAGE_PATH == auth_helpers.LANGUAGE_PATH
    assert LANGUAGE_PATH in IMPERSONATION_EXEMPT


async def test_me_follows_the_browser_until_a_language_is_chosen(env):
    me = await (await env.client.get("/board/api/me", headers={
        **headers(env.client, login(env.db, env.member), origin=False),
        "Accept-Language": "en-GB,en;q=0.9,fr;q=0.5"})).json()

    assert me["language"] == "en"


async def test_choosing_a_language_is_stored_on_the_account(env):
    resp = await env.client.put(
        LANGUAGE_PATH, json={"language": "en"},
        headers=headers(env.client, login(env.db, env.member)))

    assert resp.status == 200
    assert UserRepository(env.db).get(env.member.id).language == "en"
    assert resp.cookies["lang"].value == "en"
    me = await (await env.client.get("/board/api/me", headers={
        **headers(env.client, login(env.db, env.member), origin=False),
        "Accept-Language": "fr"})).json()
    assert me["language"] == "en"


async def test_an_unknown_language_is_refused(env):
    resp = await env.client.put(
        LANGUAGE_PATH, json={"language": "xx"},
        headers=headers(env.client, login(env.db, env.member)))

    assert resp.status == 400
    assert UserRepository(env.db).get(env.member.id).language is None


async def test_under_impersonation_the_language_is_the_admins(env):
    token = login(env.db, env.member, impersonator=env.admin)

    resp = await env.client.put(LANGUAGE_PATH, json={"language": "en"},
                                headers=headers(env.client, token))

    assert resp.status == 200
    users = UserRepository(env.db)
    assert users.get(env.admin.id).language == "en"
    assert users.get(env.member.id).language is None
