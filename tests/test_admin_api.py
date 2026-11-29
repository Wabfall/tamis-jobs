# tests/test_admin_api.py
"""The administration routes.

aiohttp's TestClient/TestServer, not pytest-aiohttp: pytest.ini declares
asyncio_mode = auto with pytest-asyncio, and the two plugins fight over the
event loop.
"""
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src import admin_audit, llm_usage
from src.auth.sessions import SESSION_COOKIE, SessionStore
from src.auth.tokens import OneTimeTokens
from src.database import Database
from src.desk.admin_api import API
from src.desk.admin_api import add_routes as add_admin_routes
from src.desk.session_api import EXIT_PATH
from src.desk.session_api import add_routes as add_session_routes
from src.users import UserRepository
from tests.auth_helpers import contract_auth_middleware, headers, login, make_user
from tests.conftest import make_job


@pytest.fixture
async def env(tmp_path):
    db = Database(str(tmp_path / "admin.db"))
    app = web.Application(middlewares=[contract_auth_middleware(db)])
    add_session_routes(app, db)
    add_admin_routes(app, db)
    admin = make_user(db, "admin@exemple.fr", "Admine", admin=True)
    member = make_user(db, "membre@exemple.fr", "Membre")
    async with TestClient(TestServer(app)) as client:
        yield SimpleNamespace(client=client, db=db, admin=admin, member=member,
                              token=login(db, admin))


def as_admin(env, *, origin=True):
    return headers(env.client, env.token, origin=origin)


def as_member(env):
    return headers(env.client, login(env.db, env.member))


async def test_a_member_cannot_list_accounts(env):
    resp = await env.client.get("/board/api/admin/users", headers=as_member(env))

    assert resp.status == 403


async def test_the_list_gives_every_account_and_the_shared_cost(env):
    UserRepository(env.db).set_chat_id(env.member.id, "777")
    llm_usage.record(env.db, user_id=env.member.id, purpose="letter",
                     input_tokens=10, output_tokens=5, cost_eur=0.30)
    llm_usage.record(env.db, user_id=None, purpose="annotate",
                     input_tokens=10, output_tokens=5, cost_eur=0.05)

    resp = await env.client.get("/board/api/admin/users", headers=as_admin(env))

    assert resp.status == 200
    data = await resp.json()
    row = next(u for u in data["users"] if u["email"] == "membre@exemple.fr")
    assert row["telegram_linked"] is True
    assert (row["is_admin"], row["is_active"]) == (False, True)
    assert row["month_cost_eur"] == pytest.approx(0.30)
    assert row["budget_eur_month"] == pytest.approx(2.0)
    assert data["common_cost_eur"] == pytest.approx(0.05)
    # Audit bug 14: the page knows its own row, to leave out the actions
    # the server refuses on it.
    assert data["me"] == env.admin.id
    assert len(data["month"]) == 7          # "2026-09"


async def test_the_detail_shows_the_member_s_ratings(env):
    job = make_job()
    env.db.save(job, filter_reason=None)
    env.db.record_rating(job.id, 2, reasons=["loin"], user_id=env.member.id)

    resp = await env.client.get(f"/board/api/admin/users/{env.member.id}",
                                headers=as_admin(env))

    assert resp.status == 200
    data = await resp.json()
    assert data["account"]["email"] == "membre@exemple.fr"
    assert [f["job_id"] for f in data["feedback"]] == [job.id]


async def test_consulting_a_detail_is_journaled(env):
    """The detail shows the same data as "view as", which is logged: consulting
    alone must be too."""
    await env.client.get(f"/board/api/admin/users/{env.member.id}",
                         headers=as_admin(env))

    entry = admin_audit.recent(env.db)[0]
    assert (entry["action"], entry["actor_id"], entry["target_id"]) == (
        "view", env.admin.id, env.member.id)


async def test_the_detail_of_an_unknown_account_is_404(env):
    resp = await env.client.get("/board/api/admin/users/99999", headers=as_admin(env))

    assert resp.status == 404


async def test_a_member_cannot_read_another_account(env):
    resp = await env.client.get(f"/board/api/admin/users/{env.admin.id}",
                                headers=as_member(env))

    assert resp.status == 403


async def test_the_audit_is_readable(env):
    admin_audit.log(env.db, actor_id=env.admin.id, action="invite",
                    target_email="x@exemple.fr")

    resp = await env.client.get("/board/api/admin/audit", headers=as_admin(env))

    assert resp.status == 200
    [entry] = (await resp.json())["entries"]
    assert (entry["action"], entry["actor_name"]) == ("invite", "Admine")


async def test_without_session_the_api_answers_401(env):
    resp = await env.client.get("/board/api/admin/users")

    assert resp.status == 401


# --- account actions ---------------------------------------------------------

def _token_of(url):
    return url.rsplit("/", 1)[1]


async def test_an_invitation_gives_a_link_to_copy(env):
    resp = await env.client.post("/board/api/admin/invitations", headers=as_admin(env),
                                 json={"email": "  Nouvelle@Exemple.fr "})

    assert resp.status == 201
    data = await resp.json()
    origin = f"http://{env.client.host}:{env.client.port}"
    assert data["url"].startswith(f"{origin}/board/invitation/")
    assert data["email"] == "nouvelle@exemple.fr"
    assert data["expires_at"]
    row = OneTimeTokens(env.db).consume(_token_of(data["url"]), "invite")
    assert row["email"] == "nouvelle@exemple.fr"
    assert admin_audit.recent(env.db)[0]["action"] == "invite"


async def test_inviting_the_same_email_twice_revokes_the_first_link(env):
    """Audit bug 15: two invitations to one address gave two valid links."""
    first = await (await env.client.post(
        "/board/api/admin/invitations", headers=as_admin(env),
        json={"email": "nouvelle@exemple.fr"})).json()
    second = await (await env.client.post(
        "/board/api/admin/invitations", headers=as_admin(env),
        json={"email": "Nouvelle@Exemple.fr"})).json()

    tokens = OneTimeTokens(env.db)
    assert tokens.peek(_token_of(first["url"]), "invite") is None
    assert tokens.consume(_token_of(second["url"]), "invite")["email"] == \
        "nouvelle@exemple.fr"


async def test_inviting_an_existing_account_is_a_conflict(env):
    resp = await env.client.post("/board/api/admin/invitations", headers=as_admin(env),
                                 json={"email": "membre@exemple.fr"})

    assert resp.status == 409


@pytest.mark.parametrize("email", ["", "pas-un-email", "a@b", 42, None])
async def test_an_invalid_email_is_refused(env, email):
    resp = await env.client.post("/board/api/admin/invitations", headers=as_admin(env),
                                 json={"email": email})

    assert resp.status == 400


async def test_a_member_cannot_invite(env):
    resp = await env.client.post("/board/api/admin/invitations", headers=as_member(env),
                                 json={"email": "x@exemple.fr"})

    assert resp.status == 403


async def test_deactivating_revokes_the_sessions(env):
    member_token = login(env.db, env.member)

    resp = await env.client.post(f"/board/api/admin/users/{env.member.id}/active",
                                 headers=as_admin(env), json={"active": False})

    assert resp.status == 200
    assert (await resp.json())["is_active"] is False
    assert SessionStore(env.db).resolve(member_token) is None
    assert admin_audit.recent(env.db)[0]["action"] == "deactivate"


async def test_reactivating_brings_the_account_back(env):
    UserRepository(env.db).set_active(env.member.id, False)

    resp = await env.client.post(f"/board/api/admin/users/{env.member.id}/active",
                                 headers=as_admin(env), json={"active": True})

    assert (await resp.json())["is_active"] is True
    assert admin_audit.recent(env.db)[0]["action"] == "activate"


async def test_an_admin_cannot_deactivate_himself(env):
    resp = await env.client.post(f"/board/api/admin/users/{env.admin.id}/active",
                                 headers=as_admin(env), json={"active": False})

    assert resp.status == 409
    assert UserRepository(env.db).get(env.admin.id).is_active is True


async def test_active_must_be_a_boolean(env):
    resp = await env.client.post(f"/board/api/admin/users/{env.member.id}/active",
                                 headers=as_admin(env), json={"active": "non"})

    assert resp.status == 400


async def test_promote_then_demote(env):
    url = f"/board/api/admin/users/{env.member.id}/admin"

    up = await env.client.post(url, headers=as_admin(env), json={"admin": True})
    assert (await up.json())["is_admin"] is True
    down = await env.client.post(url, headers=as_admin(env), json={"admin": False})
    assert (await down.json())["is_admin"] is False
    assert [e["action"] for e in admin_audit.recent(env.db)[:2]] == [
        "demote", "promote"]


async def test_an_admin_cannot_demote_himself(env):
    resp = await env.client.post(f"/board/api/admin/users/{env.admin.id}/admin",
                                 headers=as_admin(env), json={"admin": False})

    assert resp.status == 409
    assert UserRepository(env.db).get(env.admin.id).is_admin is True


async def test_the_budget_is_set(env):
    resp = await env.client.put(f"/board/api/admin/users/{env.member.id}/budget",
                                headers=as_admin(env), json={"eur_month": 5.5})

    assert resp.status == 200
    assert (await resp.json())["budget_eur_month"] == pytest.approx(5.5)
    entry = admin_audit.recent(env.db)[0]
    assert (entry["action"], entry["detail"]) == ("budget", "2.00 -> 5.50 EUR/month")


@pytest.mark.parametrize("value", [-1, 100.01, "3", True, None])
async def test_an_invalid_budget_is_refused(env, value):
    resp = await env.client.put(f"/board/api/admin/users/{env.member.id}/budget",
                                headers=as_admin(env), json={"eur_month": value})

    assert resp.status == 400


async def test_a_reset_link_targets_the_account(env):
    resp = await env.client.post(f"/board/api/admin/users/{env.member.id}/reset-link",
                                 headers=as_admin(env), json={})

    assert resp.status == 201
    data = await resp.json()
    assert "/board/reset/" in data["url"]
    row = OneTimeTokens(env.db).consume(_token_of(data["url"]), "reset")
    assert row["user_id"] == env.member.id
    assert admin_audit.recent(env.db)[0]["action"] == "reset_link"


async def test_no_reset_link_for_a_deactivated_account(env):
    UserRepository(env.db).set_active(env.member.id, False)

    resp = await env.client.post(f"/board/api/admin/users/{env.member.id}/reset-link",
                                 headers=as_admin(env), json={})

    assert resp.status == 409


async def test_deletion_needs_the_email_typed_back(env):
    resp = await env.client.delete(f"/board/api/admin/users/{env.member.id}",
                                   headers=as_admin(env),
                                   json={"confirm_email": "autre@exemple.fr"})

    assert resp.status == 400
    assert UserRepository(env.db).get(env.member.id) is not None


async def test_deletion_removes_the_account_and_keeps_a_trace(env):
    resp = await env.client.delete(f"/board/api/admin/users/{env.member.id}",
                                   headers=as_admin(env),
                                   json={"confirm_email": " MEMBRE@exemple.fr"})

    assert resp.status == 204
    assert UserRepository(env.db).get(env.member.id) is None
    entry = admin_audit.recent(env.db)[0]
    assert (entry["action"], entry["target_id"], entry["target_email"]) == (
        "delete", None, "membre@exemple.fr")


async def test_an_admin_cannot_delete_himself(env):
    resp = await env.client.delete(f"/board/api/admin/users/{env.admin.id}",
                                   headers=as_admin(env),
                                   json={"confirm_email": "admin@exemple.fr"})

    assert resp.status == 409
    assert UserRepository(env.db).get(env.admin.id) is not None


async def test_actions_on_an_unknown_account_are_404(env):
    resp = await env.client.post("/board/api/admin/users/99999/active",
                                 headers=as_admin(env), json={"active": False})

    assert resp.status == 404


async def test_another_admin_cannot_delete_account_number_one(env):
    """`_not_yourself` only protects account #1 when it is the one acting: a
    second admin must not be able to delete it either, otherwise
    `UserRepository.delete` raises an uncaught `ValueError` (500)."""
    from src.users import OWNER_USER_ID
    owner = UserRepository(env.db).get(OWNER_USER_ID)
    assert owner is not None                # account #1, seeded by the database
    second = make_user(env.db, "second@exemple.fr", "Second", admin=True)

    resp = await env.client.delete(
        f"/board/api/admin/users/{OWNER_USER_ID}",
        headers=headers(env.client, login(env.db, second)),
        json={"confirm_email": owner.email})

    assert resp.status == 409
    assert UserRepository(env.db).get(OWNER_USER_ID) is not None


# --- view as -----------------------------------------------------------------

async def test_impersonation_swaps_the_cookie(env):
    resp = await env.client.post(f"/board/api/admin/users/{env.member.id}/impersonate",
                                 headers=as_admin(env), json={})

    assert resp.status == 200
    assert (await resp.json()) == {"redirect": "/board"}
    user, impersonator = SessionStore(env.db).resolve(
        resp.cookies[SESSION_COOKIE].value)
    assert (user.id, impersonator.id) == (env.member.id, env.admin.id)
    # The original admin session is closed, not left orphaned.
    assert SessionStore(env.db).resolve(env.token) is None


async def test_every_impersonation_is_journaled(env):
    await env.client.post(f"/board/api/admin/users/{env.member.id}/impersonate",
                          headers=as_admin(env), json={})

    entry = admin_audit.recent(env.db)[0]
    assert (entry["action"], entry["actor_id"], entry["target_id"]) == (
        "impersonate", env.admin.id, env.member.id)


async def test_the_impersonated_session_is_read_only(env):
    resp = await env.client.post(f"/board/api/admin/users/{env.member.id}/impersonate",
                                 headers=as_admin(env), json={})
    borrowed = resp.cookies[SESSION_COOKIE].value

    write = await env.client.post(f"/board/api/admin/users/{env.member.id}/active",
                                  headers=headers(env.client, borrowed),
                                  json={"active": False})

    assert write.status == 403


async def test_a_round_trip_ends_on_a_plain_admin_session(env):
    resp = await env.client.post(f"/board/api/admin/users/{env.member.id}/impersonate",
                                 headers=as_admin(env), json={})
    borrowed = resp.cookies[SESSION_COOKIE].value

    back = await env.client.post(EXIT_PATH, headers=headers(env.client, borrowed))

    user, impersonator = SessionStore(env.db).resolve(
        back.cookies[SESSION_COOKIE].value)
    assert (user.id, impersonator) == (env.admin.id, None)


async def test_an_admin_cannot_impersonate_himself(env):
    resp = await env.client.post(f"/board/api/admin/users/{env.admin.id}/impersonate",
                                 headers=as_admin(env), json={})

    assert resp.status == 409


async def test_a_deactivated_account_cannot_be_opened(env):
    UserRepository(env.db).set_active(env.member.id, False)

    resp = await env.client.post(f"/board/api/admin/users/{env.member.id}/impersonate",
                                 headers=as_admin(env), json={})

    assert resp.status == 409


async def test_a_member_cannot_impersonate(env):
    resp = await env.client.post(f"/board/api/admin/users/{env.admin.id}/impersonate",
                                 headers=as_member(env), json={})

    assert resp.status == 403


# --- the page ----------------------------------------------------------------

async def test_the_page_is_served_to_an_admin(env):
    resp = await env.client.get("/board/admin", headers=as_admin(env, origin=False))

    assert resp.status == 200
    assert resp.content_type == "text/html"
    html = await resp.text()
    assert "/board/admin/admin.js" in html
    assert "/board/session-banner.js" in html


async def test_the_trailing_slash_serves_the_page_too(env):
    resp = await env.client.get("/board/admin/", headers=as_admin(env, origin=False))

    assert resp.status == 200


async def test_the_page_is_refused_to_a_member(env):
    resp = await env.client.get("/board/admin", headers=as_member(env))

    assert resp.status == 403


async def test_the_script_is_served_as_javascript(env):
    resp = await env.client.get("/board/admin/admin.js", headers=as_admin(env, origin=False))

    assert resp.status == 200
    assert resp.headers["Content-Type"].startswith("application/javascript")
    source = await resp.text()
    for path in ("/users", "/invitations", "/audit", "/impersonate",
                 "/reset-link", "/budget", "/budget-exempt", "/credits",
                 "/budget-settings", "confirm_email"):
        assert path in source


# --- overall guard -----------------------------------------------------------

def _admin_routes(app):
    """Every route under /board/admin or /board/api/admin, with its method.

    Sweeps the router rather than a hand-written list: a route added later by a
    future task is covered automatically.
    """
    routes = []
    for resource in app.router.resources():
        path = resource.canonical
        if not (path.startswith("/board/admin") or path.startswith(API)):
            continue
        if path == EXIT_PATH:
            # Batch 2 route (Task 8), not admin_api: reachable by anyone with
            # an impersonation in progress, not reserved to admins.
            continue
        for route in resource:
            if route.method != "HEAD":
                routes.append((route.method, path.replace(
                    "{user_id:[0-9]+}", "1").replace("{user_id}", "1")))
    return routes


async def test_every_admin_route_refuses_a_member(env):
    """Sweep: a member must never get through an admin route, even one added
    after this task. Complements the one-by-one tests written above, which stay
    useful for their precise error messages."""
    for method, path in _admin_routes(env.client.app):
        resp = await env.client.request(
            method, path, headers=as_member(env),
            json={} if method in ("POST", "PUT", "DELETE") else None)

        assert resp.status == 403, f"{method} {path} -> {resp.status}"


# --- applied budget (batch 3 of open preferences) ----------------------------

async def test_the_list_details_the_cost_by_stage_and_month(env):
    llm_usage.record(env.db, user_id=env.member.id, purpose="annotate",
                     input_tokens=10, output_tokens=5, cost_eur=0.10)
    llm_usage.record(env.db, user_id=env.member.id, purpose="refine",
                     input_tokens=10, output_tokens=5, cost_eur=0.20)

    data = await (await env.client.get("/board/api/admin/users",
                                       headers=as_admin(env))).json()

    row = next(u for u in data["users"] if u["id"] == env.member.id)
    [this, *older] = row["usage"]
    assert this["month"] == data["month"] and len(older) == 2
    assert this["by_purpose"] == {"annotate": 0.1, "refine": 0.2,
                                  "letter": 0.0, "mail": 0.0, "prospect": 0.0,
                                  "cv": 0.0}
    assert this["total_eur"] == pytest.approx(0.3)
    assert (row["budget_exempt"], row["budget_level"]) == (False, "ok")
    assert data["month_total_eur"] == pytest.approx(0.3)
    assert data["settings"] == {"default_eur_month": 2.0,
                                "global_cap_eur_month": llm_usage.DEFAULT_GLOBAL_CAP_EUR}
    assert len(data["common_usage"]) == 3


async def test_an_account_can_be_exempted_then_capped_again(env):
    url = f"{API}/users/{env.member.id}/budget-exempt"

    resp = await env.client.put(url, headers=as_admin(env), json={"exempt": True})
    assert resp.status == 200
    assert (await resp.json())["budget_exempt"] is True
    await env.client.put(url, headers=as_admin(env), json={"exempt": False})

    assert UserRepository(env.db).get(env.member.id).budget_exempt is False
    assert [e["detail"] for e in admin_audit.recent(env.db)[:2]] == ["capped", "exempt"]


async def test_exempt_must_be_a_boolean(env):
    resp = await env.client.put(f"{API}/users/{env.member.id}/budget-exempt",
                                headers=as_admin(env), json={"exempt": "oui"})

    assert resp.status == 400


async def test_a_credit_raises_this_month_s_ceiling(env):
    resp = await env.client.post(f"{API}/users/{env.member.id}/credits",
                                 headers=as_admin(env), json={"eur": 1.5})

    assert resp.status == 201
    row = await resp.json()
    assert row["credits_eur"] == pytest.approx(1.5)
    assert row["month_budget_eur"] == pytest.approx(3.5)
    assert row["budget_eur_month"] == pytest.approx(2.0)   # the monthly figure does not move
    entry = admin_audit.recent(env.db)[0]
    assert entry["action"] == "credit" and entry["detail"].startswith("+1.50 EUR for ")


@pytest.mark.parametrize("value", [0, -1, 100.01, "2", True, None])
async def test_an_invalid_credit_is_refused(env, value):
    resp = await env.client.post(f"{API}/users/{env.member.id}/credits",
                                 headers=as_admin(env), json={"eur": value})

    assert resp.status == 400


async def test_the_budget_settings_are_saved_and_journaled(env):
    resp = await env.client.put(f"{API}/budget-settings", headers=as_admin(env),
                                json={"default_eur_month": 3,
                                      "global_cap_eur_month": 50})

    assert resp.status == 200
    assert await resp.json() == {"default_eur_month": 3.0,
                                 "global_cap_eur_month": 50.0}
    assert llm_usage.default_budget(env.db) == 3.0
    assert admin_audit.recent(env.db)[0]["action"] == "budget_settings"


async def test_the_global_cap_can_be_removed(env):
    resp = await env.client.put(f"{API}/budget-settings", headers=as_admin(env),
                                json={"default_eur_month": 2,
                                      "global_cap_eur_month": None})

    assert resp.status == 200
    assert llm_usage.global_cap(env.db) is None


@pytest.mark.parametrize("body", [
    {"default_eur_month": -1, "global_cap_eur_month": 10},
    {"default_eur_month": 2, "global_cap_eur_month": 1000.5},
    {"global_cap_eur_month": 10},
    {"default_eur_month": 2, "global_cap_eur_month": "10"},
])
async def test_invalid_budget_settings_are_refused(env, body):
    resp = await env.client.put(f"{API}/budget-settings", headers=as_admin(env),
                                json=body)

    assert resp.status == 400
    assert llm_usage.default_budget(env.db) == 2.0


# --- the search plan (batch 5 of open preferences) ---------------------------

async def test_without_settings_the_search_plan_says_so(env):
    resp = await env.client.get(f"{API}/search-plan", headers=as_admin(env))

    assert resp.status == 200
    assert await resp.json() == {"enabled": False}




