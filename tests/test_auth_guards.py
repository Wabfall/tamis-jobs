"""The guards: who is speaking, and in what capacity. Task 7."""
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from src.auth.guards import current_user, require_admin
from src.database import Database
from src.users import User
from tests.user_fixtures import app_as, make_user


def _user(**overrides):
    fields = dict(id=2, email="b@example.com", display_name="B",
                  is_admin=False, is_active=True, telegram_chat_id=None,
                  llm_budget_eur_month=2.0,
                  created_at="2026-09-21T00:00:00+00:00", last_login_at=None)
    fields.update(overrides)
    return User(**fields)


def _request(user):
    request = make_mocked_request("GET", "/board")
    if user is not None:
        request["user"] = user
    return request


def test_current_user_returns_the_user():
    user = _user()
    assert current_user(_request(user)) is user


def test_without_user_it_is_401():
    with pytest.raises(web.HTTPUnauthorized):
        current_user(_request(None))


def test_require_admin_refuses_a_member():
    with pytest.raises(web.HTTPForbidden):
        require_admin(_request(_user()))


def test_require_admin_returns_an_admin():
    admin = _user(is_admin=True)
    assert require_admin(_request(admin)) is admin


# --- app_as / impersonation: what the 15 remaining tasks will rely on --------

async def test_app_as_speaks_for_the_given_account(tmp_path):
    db = Database(str(tmp_path / "guards-speaker.db"))
    someone = make_user(db, "quelquun@exemple.fr", "Quelquun")

    async def whoami(request):
        return web.json_response({"id": current_user(request).id})

    app = app_as(db, someone.id)
    app.router.add_get("/whoami", whoami)
    async with TestClient(TestServer(app)) as client:
        payload = await (await client.get("/whoami")).json()

    assert payload == {"id": someone.id}


async def test_app_as_can_simulate_impersonation(tmp_path):
    """An admin impersonating a member: `request['user']` is the victim,
    `request['impersonator']` is the admin holding the mouse."""
    db = Database(str(tmp_path / "guards-impersonation.db"))
    admin = make_user(db, "admin@exemple.fr", "Admin", admin=True)
    victim = make_user(db, "victime@exemple.fr", "Victime")

    async def whoami(request):
        return web.json_response({
            "user_id": current_user(request).id,
            "impersonator_id": (request["impersonator"].id
                                 if request["impersonator"] else None),
        })

    app = app_as(db, victim.id, impersonator_id=admin.id)
    app.router.add_get("/whoami", whoami)
    async with TestClient(TestServer(app)) as client:
        payload = await (await client.get("/whoami")).json()

    assert payload == {"user_id": victim.id, "impersonator_id": admin.id}


async def test_require_admin_refuses_an_admin_impersonating_a_member(tmp_path):
    """The inversion that goes unnoticed: under impersonation, `require_admin`
    must judge the displayed identity (the victim, non-admin), never the one
    impersonating. Otherwise an admin would regain their powers by passing
    themselves off as anybody."""
    db = Database(str(tmp_path / "guards-impersonation-admin-only.db"))
    admin = make_user(db, "admin2@exemple.fr", "Admin", admin=True)
    victim = make_user(db, "victime2@exemple.fr", "Victime")

    async def admin_only(request):
        require_admin(request)
        return web.json_response({"ok": True})

    app = app_as(db, victim.id, impersonator_id=admin.id)
    app.router.add_get("/admin-only", admin_only)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/admin-only")

    assert resp.status == 403


def test_app_as_refuses_an_unknown_user_id(tmp_path):
    """An invented id must not degrade into `request['user'] = None`: a handler
    calling `current_user` would see a well-formed 401, which would pass for a
    real authentication test while the fixture itself is misused."""
    db = Database(str(tmp_path / "guards-unknown-user.db"))
    with pytest.raises(LookupError):
        app_as(db, 999999)


def test_app_as_refuses_an_unknown_impersonator_id(tmp_path):
    """Same trap on the impersonation side: an invented `impersonator_id` must
    not degrade into `request['impersonator'] = None`, which would silently
    turn an impersonation test into a test without impersonation."""
    db = Database(str(tmp_path / "guards-unknown-impersonator.db"))
    member = make_user(db, "membre3@exemple.fr", "Membre")
    with pytest.raises(LookupError):
        app_as(db, member.id, impersonator_id=999999)
