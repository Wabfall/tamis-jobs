# src/desk/admin_api.py
"""Administration: accounts, single-use links, consultation, impersonation.

Every handler starts with `require_admin`. Batch 1's middleware has already
refused requests without a session and writes under impersonation; the guard
adds the role, and nothing else.

No account rule is rewritten here: everything goes through
`UserRepository`, `SessionStore` and `OneTimeTokens`. This module validates
inputs, applies the admin's own guards (not sawing off the branch one sits
on), logs, and that is all. Its messages speak the reader's language
(`tr`).
"""
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiohttp import web

from src import admin_audit, admin_queries, llm_usage, search_plan, source_monitor
from src.auth.guards import require_admin
from src.auth.sessions import SESSION_COOKIE, SessionStore, set_session_cookie
from src.auth.tokens import OneTimeTokens
from src.database import Database
from src.i18n import localise, localise_tree
from src.i18n.web import page as i18n_page
from src.i18n.web import request_language, tr
from src.users import UserRepository

logger = logging.getLogger(__name__)

ADMIN_DB = web.AppKey("admin_db", Database)
# The search plan settings and the multi-user flag, set by `add_routes`: the
# page shows the plan the next cycle will run.
ADMIN_COLLECT = web.AppKey("admin_collect", object)
ADMIN_MULTI_USER = web.AppKey("admin_multi_user", bool)
# The sources the collection built and the job boards config.yml declares, on
# or off: the monitoring section (`source_monitor`).
ADMIN_SOURCES = web.AppKey("admin_sources", list)
ADMIN_BOARDS = web.AppKey("admin_boards", list)
API = "/board/api/admin"
_STATIC = Path(__file__).parent / "static"
# An invitation travels through a channel the tool does not control
# (message, SMS): seven days, as in the spec. A reset opens an existing
# account, with its ratings and applications: one day is enough.
INVITE_TTL = timedelta(days=7)
RESET_TTL = timedelta(hours=24)
# An input guard, not a policy: 100 EUR/month is already fifty times the
# default budget. Also holds for a top-up and for new accounts' budget; the
# global cap, which covers everyone, has its own.
MAX_BUDGET_EUR = 100.0
MAX_GLOBAL_CAP_EUR = 1000.0
# Deliberately loose: it catches typos, not RFC 5322.
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _db(request) -> Database:
    return request.app[ADMIN_DB]


def _users(request) -> UserRepository:
    return UserRepository(_db(request))


def _target(request):
    """The account the URL targets, or 404. The route only accepts digits."""
    user = _users(request).get(int(request.match_info["user_id"]))
    if user is None:
        raise web.HTTPNotFound(text=tr("unknown account"))
    return user


def _row(request, user) -> dict:
    db = _db(request)
    return admin_queries.account_row(
        db, user, mail_linked=user.id in admin_queries.linked_mail_user_ids(db))


async def _body(request) -> dict:
    try:
        body = await request.json()
    except Exception:
        raise web.HTTPBadRequest(
            text=tr("unreadable body: JSON expected")) from None
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text=tr("JSON object expected"))
    return body


def _bool_field(body: dict, field: str) -> bool:
    value = body.get(field)
    if not isinstance(value, bool):
        raise web.HTTPBadRequest(text=tr("{field}: boolean expected",
                                         field=field))
    return value


# What `_not_yourself` refuses, one sentence per action.
_NOT_YOURSELF = {
    "deactivate": "cannot deactivate your own account: at least one active "
                  "admin must remain",
    "demote": "cannot demote your own account: at least one active admin "
              "must remain",
    "delete": "cannot delete your own account: at least one active admin "
              "must remain",
}


def _not_yourself(admin, target, what: str) -> None:
    """The guard that always leaves at least one active admin: the one
    acting."""
    if admin.id == target.id:
        raise web.HTTPConflict(text=tr(_NOT_YOURSELF[what]))


def _base_url(request) -> str:
    """The origin as the browser sees it, for a link that works once copied.

    Behind Caddy, `request.scheme` is http. The Origin, required by batch 1
    on every write, carries the real scheme and the real host.
    """
    origin = request.headers.get("Origin")
    return origin.rstrip("/") if origin else f"{request.scheme}://{request.host}"


def _expires(ttl: timedelta) -> str:
    return (datetime.now(timezone.utc) + ttl).isoformat(timespec="seconds")


async def invite_handler(request):
    admin = require_admin(request)
    body = await _body(request)
    email = body.get("email")
    if not isinstance(email, str) or not _EMAIL.match(email.strip()):
        raise web.HTTPBadRequest(text=tr("invalid email"))
    email = email.strip().lower()
    if _users(request).get_by_email(email) is not None:
        raise web.HTTPConflict(
            text=tr("an account already exists for this email"))
    db = _db(request)
    token = OneTimeTokens(db).issue("invite", email=email, created_by=admin.id,
                                    ttl=INVITE_TTL)
    admin_audit.log(db, actor_id=admin.id, action="invite", target_email=email)
    logger.info("admin: %s invites %s", admin.email, email)
    return web.json_response({
        "email": email,
        "url": f"{_base_url(request)}/board/invitation/{token}",
        "expires_at": _expires(INVITE_TTL),
    }, status=201)


async def active_handler(request):
    admin = require_admin(request)
    target = _target(request)
    active = _bool_field(await _body(request), "active")
    if not active:
        _not_yourself(admin, target, "deactivate")
    db = _db(request)
    _users(request).set_active(target.id, active)
    if not active:
        # Without this, a deactivated account would keep its open tabs for
        # thirty days. On reactivation there is nothing to revoke.
        SessionStore(db).revoke_all(target.id)
    admin_audit.log(db, actor_id=admin.id,
                    action="activate" if active else "deactivate",
                    target_id=target.id, target_email=target.email)
    logger.info("admin: %s %s %s", admin.email,
                "reactivates" if active else "deactivates", target.email)
    return web.json_response(_row(request, _users(request).get(target.id)))


async def admin_role_handler(request):
    admin = require_admin(request)
    target = _target(request)
    promote = _bool_field(await _body(request), "admin")
    if not promote:
        _not_yourself(admin, target, "demote")
    _users(request).set_admin(target.id, promote)
    admin_audit.log(_db(request), actor_id=admin.id,
                    action="promote" if promote else "demote",
                    target_id=target.id, target_email=target.email)
    logger.info("admin: %s %s %s", admin.email,
                "promotes" if promote else "demotes", target.email)
    return web.json_response(_row(request, _users(request).get(target.id)))


def _amount(body: dict, field: str, high: float, *, low: float = 0.0,
            strict: bool = False, nullable: bool = False) -> float | None:
    """An amount in euros in [low, high] (]low, high] if `strict`)."""
    value = body.get(field)
    if nullable and value is None:
        return None
    # `bool` first: True is an int in Python.
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not low <= value <= high or (strict and value == low)
            or value != value):
        if strict:
            message = tr("{field}: number above {low} and up to {high} expected",
                         field=field, low=f"{low:g}", high=f"{high:g}")
        else:
            message = tr("{field}: number between {low} and {high} expected",
                         field=field, low=f"{low:g}", high=f"{high:g}")
        raise web.HTTPBadRequest(text=message)
    return float(value)


async def budget_handler(request):
    admin = require_admin(request)
    target = _target(request)
    value = _amount(await _body(request), "eur_month", MAX_BUDGET_EUR)
    _users(request).set_budget(target.id, value)
    admin_audit.log(_db(request), actor_id=admin.id, action="budget",
                    target_id=target.id, target_email=target.email,
                    detail=f"{target.llm_budget_eur_month:.2f} -> {value:.2f} EUR/month")
    return web.json_response(_row(request, _users(request).get(target.id)))


async def budget_exempt_handler(request):
    admin = require_admin(request)
    target = _target(request)
    exempt = _bool_field(await _body(request), "exempt")
    _users(request).set_budget_exempt(target.id, exempt)
    admin_audit.log(_db(request), actor_id=admin.id, action="budget_exempt",
                    target_id=target.id, target_email=target.email,
                    detail="exempt" if exempt else "capped")
    return web.json_response(_row(request, _users(request).get(target.id)))


async def credit_handler(request):
    """"+X EUR this month": a top-up that expires on its own on the 1st."""
    admin = require_admin(request)
    target = _target(request)
    eur = _amount(await _body(request), "eur", MAX_BUDGET_EUR, strict=True)
    db = _db(request)
    llm_usage.add_credit(db, target.id, eur, created_by=admin.id)
    admin_audit.log(db, actor_id=admin.id, action="credit",
                    target_id=target.id, target_email=target.email,
                    detail=f"+{eur:.2f} EUR for {llm_usage.month_key()}")
    return web.json_response(_row(request, _users(request).get(target.id)), status=201)


def _settings(db) -> dict:
    return {"default_eur_month": llm_usage.default_budget(db),
            "global_cap_eur_month": llm_usage.global_cap(db)}


async def budget_settings_handler(request):
    """New accounts' budget and the global cap. `null`: no cap."""
    admin = require_admin(request)
    body = await _body(request)
    default = _amount(body, "default_eur_month", MAX_BUDGET_EUR)
    cap = _amount(body, "global_cap_eur_month", MAX_GLOBAL_CAP_EUR, nullable=True)
    db = _db(request)
    before = _settings(db)
    llm_usage.set_default_budget(db, default)
    llm_usage.set_global_cap(db, cap)
    admin_audit.log(db, actor_id=admin.id, action="budget_settings",
                    detail=f"new accounts {before['default_eur_month']:.2f} -> "
                           f"{default:.2f} EUR/month; global cap "
                           f"{before['global_cap_eur_month']} -> {cap} EUR/month")
    return web.json_response(_settings(db))


async def reset_link_handler(request):
    admin = require_admin(request)
    target = _target(request)
    if not target.is_active:
        raise web.HTTPConflict(
            text=tr("account deactivated: reactivate it first"))
    db = _db(request)
    token = OneTimeTokens(db).issue("reset", email=target.email, user_id=target.id,
                                    created_by=admin.id, ttl=RESET_TTL)
    admin_audit.log(db, actor_id=admin.id, action="reset_link",
                    target_id=target.id, target_email=target.email)
    logger.info("admin: %s generates a reset link for %s",
                admin.email, target.email)
    return web.json_response({
        "email": target.email,
        "url": f"{_base_url(request)}/board/reset/{token}",
        "expires_at": _expires(RESET_TTL),
    }, status=201)


async def delete_handler(request):
    admin = require_admin(request)
    target = _target(request)
    _not_yourself(admin, target, "delete")
    confirm = (await _body(request)).get("confirm_email")
    # Typing the email rather than clicking "OK": deletion cascades (ratings,
    # applications, opportunities) and cannot be undone.
    if not isinstance(confirm, str) or confirm.strip().casefold() != target.email.casefold():
        raise web.HTTPBadRequest(
            text=tr("confirmation: type the account's email exactly"))
    db = _db(request)
    # Full cascade, impersonation sessions included: `impersonator_id` is ON
    # DELETE CASCADE (contract amendment, point 5).
    try:
        _users(request).delete(target.id)
    except ValueError as e:
        # Account no. 1 refuses its own deletion even when asked by another
        # admin: `_not_yourself` only protects it when it is the one acting,
        # not when another admin targets it.
        raise web.HTTPConflict(
            text=localise(request_language(request), e)) from None
    # After the deletion, hence without target_id: the foreign key would
    # refuse it. The email is enough to know who left.
    admin_audit.log(db, actor_id=admin.id, action="delete",
                    target_email=target.email, detail=target.display_name)
    logger.warning("admin: %s deletes the account %s", admin.email, target.email)
    return web.Response(status=204)


async def users_handler(request):
    admin = require_admin(request)
    db = _db(request)
    now = datetime.now(timezone.utc)
    return web.json_response({
        "month": now.strftime("%Y-%m"),
        # What nobody pays: the old scoring path, the annotations no account
        # wanted, the unmatched emails.
        "common_cost_eur": round(llm_usage.month_cost(db, None, now=now), 4),
        "common_usage": admin_queries.usage_months(db, None, now=now),
        "month_total_eur": round(llm_usage.month_total(db, now=now), 4),
        "settings": _settings(db),
        # The admin's own row: the page leaves out the actions
        # `_not_yourself` would refuse (audit bug 14).
        "me": admin.id,
        "users": admin_queries.account_rows(db, _users(request).list_all(), now=now),
    })


async def user_handler(request):
    admin = require_admin(request)
    target = _target(request)
    # Consulting an account gives access to the same data as "view as"
    # (criteria, ratings, applications, opportunities): same log.
    admin_audit.log(_db(request), actor_id=admin.id, action="view",
                    target_id=target.id, target_email=target.email)
    return web.json_response(admin_queries.user_detail(_db(request), target))


async def search_plan_handler(request):
    """The search plan (batch 5): sources, quotas, queries and yield."""
    require_admin(request)
    if ADMIN_COLLECT not in request.app:
        return web.json_response({"enabled": False})
    summary = search_plan.summary(_db(request), request.app[ADMIN_COLLECT],
                                  multi_user=request.app[ADMIN_MULTI_USER])
    return web.json_response(localise_tree(request_language(request),
                                           {"enabled": True, **summary}))


async def sources_handler(request):
    """Monitoring: the state of each job board and of the career pages."""
    require_admin(request)
    return web.json_response(source_monitor.snapshot(
        _db(request), request.app[ADMIN_SOURCES], request.app[ADMIN_BOARDS]))


async def audit_handler(request):
    require_admin(request)
    return web.json_response({"entries": admin_audit.recent(_db(request))})


async def impersonate_handler(request):
    admin = require_admin(request)
    target = _target(request)
    if target.id == admin.id:
        raise web.HTTPConflict(text=tr("this is already your account"))
    if not target.is_active:
        raise web.HTTPConflict(text=tr(
            "account deactivated: its session would be refused on the first "
            "page"))
    db = _db(request)
    sessions = SessionStore(db)
    token = sessions.create(target.id, impersonator_id=admin.id)
    current = request.cookies.get(SESSION_COOKIE)
    if current:
        sessions.revoke(current)
    admin_audit.log(db, actor_id=admin.id, action="impersonate",
                    target_id=target.id, target_email=target.email)
    # warning and not info: it is the widest access the tool gives, it must
    # stand out in the container's log as much as in the table.
    logger.warning("admin: %s opens the account of %s read-only",
                   admin.email, target.email)
    response = web.json_response({"redirect": "/board"})
    set_session_cookie(response, token)
    return response


async def page_handler(request):
    # The guard before the file: the page holds nothing sensitive, but a
    # member loading it would only see a cascade of 403s.
    require_admin(request)
    return i18n_page(request, _STATIC / "admin.html")


async def script_handler(request):
    require_admin(request)
    # Type set by hand: `mimetypes` reads the Windows registry, which
    # sometimes returns text/plain for .js, and the browser then refuses the
    # script.
    return web.FileResponse(
        _STATIC / "admin.js",
        headers={"Content-Type": "application/javascript; charset=utf-8"},
    )


def add_routes(app: web.Application, db: Database, *, collect=None,
               multi_user: bool = False, sources=(), boards=()) -> None:
    app[ADMIN_DB] = db
    app[ADMIN_SOURCES] = list(sources)
    app[ADMIN_BOARDS] = list(boards)
    if collect is not None:
        app[ADMIN_COLLECT] = collect
    app[ADMIN_MULTI_USER] = multi_user
    app.router.add_get("/board/admin", page_handler)
    # aiohttp does not normalise the trailing slash: without this route, a
    # bookmark on /board/admin/ returns 404 and the page looks missing.
    app.router.add_get("/board/admin/", page_handler)
    app.router.add_get("/board/admin/admin.js", script_handler)
    app.router.add_get(f"{API}/users", users_handler)
    app.router.add_get(f"{API}/users/{{user_id:[0-9]+}}", user_handler)
    app.router.add_get(f"{API}/audit", audit_handler)
    app.router.add_get(f"{API}/search-plan", search_plan_handler)
    app.router.add_get(f"{API}/sources", sources_handler)
    app.router.add_post(f"{API}/invitations", invite_handler)
    user = f"{API}/users/{{user_id:[0-9]+}}"
    app.router.add_post(f"{user}/active", active_handler)
    app.router.add_post(f"{user}/admin", admin_role_handler)
    app.router.add_put(f"{API}/budget-settings", budget_settings_handler)
    app.router.add_put(f"{user}/budget", budget_handler)
    app.router.add_put(f"{user}/budget-exempt", budget_exempt_handler)
    app.router.add_post(f"{user}/credits", credit_handler)
    app.router.add_post(f"{user}/reset-link", reset_link_handler)
    app.router.add_delete(user, delete_handler)
    app.router.add_post(f"{user}/impersonate", impersonate_handler)
