import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from aiohttp import web

from src.auth.sessions import (SESSION_COOKIE, SESSION_TTL, SessionStore,
                               clear_session_cookie, set_session_cookie)
from src.auth.tokens import hash_token
from src.database import Database
from src.users import UserRepository

PASSWORD = "un mot de passe assez long"


class Clock:
    def __init__(self):
        self.now = datetime(2026, 9, 21, 12, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "sessions.db"))


@pytest.fixture
def repo(db):
    return UserRepository(db)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(db, clock):
    return SessionStore(db, clock=clock)


def test_a_session_resolves_to_its_user(store, repo):
    user = repo.create("a@example.com", "A", PASSWORD)

    token = store.create(user.id)

    assert store.resolve(token) == (user, None)


def test_only_the_hash_is_stored(store, repo, db):
    user = repo.create("a@example.com", "A", PASSWORD)
    token = store.create(user.id)

    with db._conn() as conn:
        stored = conn.execute("SELECT token_hash FROM sessions").fetchone()[0]

    assert stored == hash_token(token) != token


def test_a_session_lasts_thirty_days(store, repo, clock, db):
    user = repo.create("a@example.com", "A", PASSWORD)
    token = store.create(user.id)

    clock.now += SESSION_TTL - timedelta(seconds=1)
    assert store.resolve(token) is not None

    clock.now += timedelta(seconds=2)
    assert store.resolve(token) is None
    with db._conn() as conn:        # the expired row is deleted on the way
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0


def test_a_deactivated_user_loses_his_sessions_at_once(store, repo):
    user = repo.create("a@example.com", "A", PASSWORD)
    token = store.create(user.id)

    repo.set_active(user.id, False)

    assert store.resolve(token) is None


def test_revoke_and_revoke_all(store, repo):
    user = repo.create("a@example.com", "A", PASSWORD)
    first, second, third = (store.create(user.id) for _ in range(3))

    store.revoke(first)
    assert store.resolve(first) is None and store.resolve(second) is not None

    store.revoke_all(user.id)
    assert store.resolve(second) is None and store.resolve(third) is None


def test_revoked_session_cannot_be_reused(store, repo):
    """Session fixation: revoke() must really kill the token, not just make it
    temporarily invalid."""
    user = repo.create("a@example.com", "A", PASSWORD)
    token = store.create(user.id)

    store.revoke(token)

    assert store.resolve(token) is None
    assert store.resolve(token) is None    # replaying does not resurrect it


def test_create_never_reuses_a_token(store, repo):
    user = repo.create("a@example.com", "A", PASSWORD)

    tokens = {store.create(user.id) for _ in range(50)}

    assert len(tokens) == 50


def test_an_impersonation_session_carries_the_admin(store, repo):
    admin = repo.create("admin@example.com", "Admin", PASSWORD, is_admin=True)
    user = repo.create("a@example.com", "A", PASSWORD)

    token = store.create(user.id, impersonator_id=admin.id)

    assert store.resolve(token) == (user, admin)


def test_an_impersonation_by_someone_no_longer_admin_is_void(store, repo):
    admin = repo.create("admin@example.com", "Admin", PASSWORD, is_admin=True)
    user = repo.create("a@example.com", "A", PASSWORD)
    token = store.create(user.id, impersonator_id=admin.id)

    repo.set_admin(admin.id, False)

    assert store.resolve(token) is None


def test_revoke_all_also_closes_impersonation_sessions_opened_by_the_user(
        store, repo):
    """The fix of the `ensure_owner` twin (Task 4): an impersonation session
    opened BY the revoked account carries user_id = victim, impersonator_id =
    that account, so `WHERE user_id = ?` alone does not touch it. Without the
    OR on impersonator_id, an attacker who opened an impersonation before their
    password was changed or their account disabled would keep full access to
    the impersonated account after revoke_all(attacker), through the
    impersonation exit that gives them a fresh session."""
    admin = repo.create("admin@example.com", "Admin", PASSWORD, is_admin=True)
    victim = repo.create("victim@example.com", "Victim", PASSWORD)
    impersonation = store.create(victim.id, impersonator_id=admin.id)
    own_session = store.create(admin.id)

    store.revoke_all(admin.id)

    assert store.resolve(impersonation) is None
    assert store.resolve(own_session) is None


def test_revoke_all_does_not_touch_other_accounts(store, repo):
    """Safeguard against a future change of revoke_all's OR: revoking A must
    never log B out."""
    a = repo.create("a@example.com", "A", PASSWORD)
    b = repo.create("b@example.com", "B", PASSWORD)
    token_b = store.create(b.id)

    store.revoke_all(a.id)

    assert store.resolve(token_b) is not None


def test_an_impersonation_session_does_not_survive_the_victim_s_deactivation(
        store, repo):
    """The counterpart of the test on the demoted impersonator: an admin
    viewing "as" someone whose account was just closed must not be able to keep
    manipulating it."""
    admin = repo.create("admin@example.com", "Admin", PASSWORD, is_admin=True)
    victim = repo.create("victim@example.com", "Victim", PASSWORD)
    token = store.create(victim.id, impersonator_id=admin.id)

    repo.set_active(victim.id, False)

    assert store.resolve(token) is None


def test_resolve_returns_none_instead_of_raising_when_the_database_is_locked(
        store, repo, db, clock, monkeypatch):
    """The lazy cleanup of an expired session is a DELETE: on a database
    write-locked by another process (sqlite3 CLI on data/jobs.db, a snapshot),
    it must not propagate OperationalError up to the middleware (async,
    synchronous call: an uncaught exception there freezes the event loop for
    the busy_timeout instead of a simple redirect to /login)."""
    user = repo.create("a@example.com", "A", PASSWORD)
    token = store.create(user.id)
    clock.now += SESSION_TTL + timedelta(seconds=1)

    # Short connections for this test only: no need to wait for the default
    # busy_timeout (5 s) to prove that resolve() does not crash.
    def fast_conn():
        conn = sqlite3.connect(db._path, timeout=0.05)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn
    monkeypatch.setattr(db, "_conn", fast_conn)

    locker = fast_conn()
    locker.execute("BEGIN IMMEDIATE")   # write lock, without releasing it
    try:
        assert store.resolve(token) is None
    finally:
        locker.rollback()
        locker.close()


@pytest.mark.parametrize("garbage", ["", "x", None, 12345, b"octets", ["liste"]])
def test_garbage_resolves_to_none(store, garbage):
    assert store.resolve(garbage) is None


@pytest.mark.parametrize("garbage", ["", None, 12345, b"octets", ["liste"]])
def test_revoke_on_garbage_does_nothing(store, garbage):
    store.revoke(garbage)    # must not raise


def test_the_cookie_is_http_only_secure_lax_and_thirty_days():
    response = web.Response()

    set_session_cookie(response, "jeton")

    morsel = response.cookies[SESSION_COOKIE]
    assert morsel.value == "jeton"
    assert morsel["httponly"] is True and morsel["secure"] is True
    assert morsel["samesite"] == "Lax" and morsel["path"] == "/board"
    assert morsel["max-age"] == str(30 * 24 * 3600)


def test_clearing_the_cookie_expires_it():
    response = web.Response()

    clear_session_cookie(response)

    assert response.cookies[SESSION_COOKIE]["max-age"] == "0"
