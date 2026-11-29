"""Quarter, project 3: Gmail per account and self-service."""
import io
import json
import zipfile

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.fernet import Fernet

from src import applications
from src.auth.pages import RESET_SENDER
from src.auth.pages import add_routes as add_auth_routes
from src.auth.tokens import OneTimeTokens
from src.database import Database
from src.desk import account_api
from src.desk.api import add_routes
from src.mail import accounts as gmail_accounts
from src.mail.pipeline import MailOutcome
from src.users import UserRepository
from tests.conftest import make_job
from tests.user_fixtures import PASSWORD, app_as, make_user

KEY = Fernet.generate_key().decode()
ENV = {"GMAIL_WEB_CLIENT_ID": "web-id", "GMAIL_WEB_CLIENT_SECRET": "web-secret",
       "GMAIL_CLIENT_ID": "desk-id", "GMAIL_CLIENT_SECRET": "desk-secret",
       "GMAIL_TOKEN_KEY": KEY}


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "s.db"))


# --- forgotten password --------------------------------------------------------

@pytest.fixture
async def auth(db):
    app = web.Application()
    add_auth_routes(app, db)
    sent = []

    async def sender(user, url):
        sent.append((user.id, url))
    app[RESET_SENDER] = sender
    async with TestClient(TestServer(app)) as client:
        yield client, sent


async def test_a_linked_account_gets_its_reset_link_on_telegram(db, auth):
    client, sent = auth
    user = make_user(db, "b@exemple.fr")
    UserRepository(db).set_chat_id(user.id, "77")
    resp = await client.post("/board/forgot", data={"email": "B@exemple.fr"},
                             allow_redirects=False)
    assert resp.status == 303 and resp.headers["Location"].endswith("error=sent")
    assert len(sent) == 1 and sent[0][0] == user.id
    token = sent[0][1].rsplit("/", 1)[1]
    assert OneTimeTokens(db).peek(token, "reset")["user_id"] == user.id


async def test_the_answer_says_nothing_about_who_has_an_account(db, auth):
    client, sent = auth
    make_user(db, "nolink@exemple.fr")          # exists, but no Telegram
    for email in ("nolink@exemple.fr", "nobody@exemple.fr"):
        resp = await client.post("/board/forgot", data={"email": email},
                                 allow_redirects=False)
        assert resp.headers["Location"].endswith("error=sent")
    assert sent == []


async def test_the_forgot_page_is_throttled(db, auth):
    client, _ = auth
    for _ in range(5):
        await client.post("/board/forgot", data={"email": "x@exemple.fr"},
                          allow_redirects=False)
    resp = await client.post("/board/forgot", data={"email": "x@exemple.fr"},
                             allow_redirects=False)
    assert resp.headers["Location"].endswith("error=throttled")


def test_the_forgot_page_is_public():
    from src.auth.middleware import is_public
    assert is_public("/board/forgot")


# --- my account ----------------------------------------------------------------

@pytest.fixture
async def as_member(db, tmp_path):
    user = make_user(db, "m@exemple.fr", "Membre")
    app = app_as(db, user.id)
    add_routes(app, db, letters_dir=str(tmp_path / "letters"),
               gmail_app=gmail_accounts.OAuthApp.from_env(ENV),
               public_origin="https://board.test")
    async with TestClient(TestServer(app)) as client:
        yield client, user


async def test_changing_the_password_closes_the_other_sessions(db, as_member):
    from src.auth.sessions import SessionStore
    client, user = as_member
    SessionStore(db).create(user.id)
    SessionStore(db).create(user.id)

    resp = await client.post("/board/api/account/password", json={
        "current": "faux", "password": "x" * 12, "password2": "x" * 12})
    assert resp.status == 403
    resp = await client.post("/board/api/account/password", json={
        "current": PASSWORD, "password": "short", "password2": "short"})
    assert resp.status == 400
    resp = await client.post("/board/api/account/password", json={
        "current": PASSWORD, "password": "nouveau mot de passe",
        "password2": "nouveau mot de passe"})
    assert resp.status == 200
    assert UserRepository(db).verify(user.email, "nouveau mot de passe")
    with db._conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id = ?",
                            (user.id,)).fetchone()[0] == 1   # the new one


async def test_the_export_holds_my_rows_my_files_and_no_secret(db, as_member, tmp_path):
    client, user = as_member
    mine, theirs = make_job(url="https://x/1"), make_job(url="https://x/2")
    db.save(mine, filter_reason=None)
    db.save(theirs, filter_reason=None)
    db.record_rating(mine.id, 5, user_id=user.id)
    db.record_rating(theirs.id, 1, user_id=1)
    applications.save(db, user.id, mine, "Ma lettre",
                      letters_dir=str(tmp_path / "letters"))
    gmail_accounts.GmailAccounts(db, gmail_accounts.OAuthApp.from_env(ENV)).save(
        user.id, "m@gmail.com", "refresh-secret")

    resp = await client.get("/board/api/account/export")
    assert resp.status == 200 and resp.content_type == "application/zip"
    archive = zipfile.ZipFile(io.BytesIO(await resp.read()))
    names = set(archive.namelist())
    assert {"account.json", "feedback.json", "applications.json",
            "application_events.json", "gmail.json"} <= names
    assert any(n.startswith("files/") for n in names)
    account = json.loads(archive.read("account.json"))
    assert "password_hash" not in account and account["email"] == user.email
    feedback = json.loads(archive.read("feedback.json"))
    assert [f["job_id"] for f in feedback] == [mine.id]
    everything = b"".join(archive.read(n) for n in names)
    assert b"refresh-secret" not in everything
    assert "user_gmail.json" not in names and "sessions.json" not in names


async def test_deleting_my_account_takes_everything_with_it(db, as_member, tmp_path):
    client, user = as_member
    job = make_job(url="https://x/3")
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=user.id)
    applications.save(db, user.id, job, "x", letters_dir=str(tmp_path / "letters"))
    with db._conn() as conn:
        conn.execute("UPDATE jobs SET added_by = ? WHERE id = ?", (user.id, job.id))
    db.set_state(f"user:{user.id}:alerts:2026-11-08", "2")

    resp = await client.post("/board/api/account/delete",
                             json={"password": PASSWORD, "confirm": "oui"})
    assert resp.status == 400
    resp = await client.post("/board/api/account/delete",
                             json={"password": "faux", "confirm": "SUPPRIMER"})
    assert resp.status == 403
    resp = await client.post("/board/api/account/delete",
                             json={"password": PASSWORD, "confirm": "supprimer"})
    assert resp.status == 200

    assert UserRepository(db).get(user.id) is None
    assert db.get_by_id(job.id) is None
    assert not (tmp_path / "letters" / str(user.id)).exists()
    with db._conn() as conn:
        for table in ("applications", "application_events", "feedback"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id = ?",
                                (user.id,)).fetchone()[0] == 0
    assert db.get_state(f"user:{user.id}:alerts:2026-11-08") == ""


async def test_the_owner_and_the_last_admin_cannot_delete_themselves(db, tmp_path):
    admin = make_user(db, "a@exemple.fr", admin=True)
    UserRepository(db).set_admin(1, False)
    for user_id in (1, admin.id):
        app = app_as(db, user_id)
        add_routes(app, db)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/board/api/account/delete", json={
                "password": PASSWORD, "confirm": "DELETE"})
            assert resp.status == 409
    assert UserRepository(db).get(admin.id) is not None


async def test_the_account_page_and_its_script_are_served(as_member):
    client, _ = as_member
    for path in ("/board/account", "/board/account.js"):
        resp = await client.get(path)
        assert resp.status == 200, path


# --- Gmail per account ---------------------------------------------------------

def test_without_the_key_gmail_per_account_is_off():
    assert gmail_accounts.OAuthApp.from_env({**ENV, "GMAIL_TOKEN_KEY": ""}) is None
    assert gmail_accounts.OAuthApp.from_env({**ENV, "GMAIL_TOKEN_KEY": "court"}) is None


def test_the_token_is_stored_encrypted_and_read_back(db):
    app = gmail_accounts.OAuthApp.from_env(ENV)
    store = gmail_accounts.GmailAccounts(db, app)
    store.save(1, "me@gmail.com", "refresh-123")
    with db._conn() as conn:
        raw = conn.execute("SELECT refresh_token_enc FROM user_gmail").fetchone()[0]
    assert "refresh-123" not in raw
    assert store.token(1) == "refresh-123"
    assert store.client_for(1)._client_id == "web-id"


def test_the_owner_environment_token_is_adopted_once_with_its_desktop_client(db):
    app = gmail_accounts.OAuthApp.from_env(ENV)
    env = {**ENV, "GMAIL_REFRESH_TOKEN": "owner-token"}
    assert gmail_accounts.adopt_environment_token(db, app, env) is True
    assert gmail_accounts.adopt_environment_token(db, app, env) is False
    client = gmail_accounts.GmailAccounts(db, app).client_for(1)
    assert client._client_id == "desk-id" and client._refresh_token == "owner-token"


def test_a_dead_token_is_told_once_and_leaves_the_loop(db):
    store = gmail_accounts.GmailAccounts(db, gmail_accounts.OAuthApp.from_env(ENV))
    store.save(1, "me@gmail.com", "t")
    assert store.mark(1, error="revoked") is True
    assert store.mark(1, error="revoked") is False
    assert store.connected_ids() == []
    store.save(1, "me@gmail.com", "t2")              # reconnected
    assert store.connected_ids() == [1]


def test_the_consent_asks_for_read_only_and_a_refresh_token():
    url = gmail_accounts.OAuthApp.from_env(ENV).consent_url("https://b/cb", "st")
    assert "gmail.readonly" in url and "access_type=offline" in url
    assert "prompt=consent" in url and "state=st" in url


async def test_connecting_goes_to_google_and_back_with_this_accounts_state(
        db, as_member, monkeypatch):
    client, user = as_member
    resp = await client.get("/board/account/gmail/connect", allow_redirects=False)
    assert resp.status == 302
    location = resp.headers["Location"]
    assert location.startswith(gmail_accounts.AUTH_URL)
    from urllib.parse import parse_qs, urlsplit
    query = parse_qs(urlsplit(location).query)
    assert query["redirect_uri"] == ["https://board.test/board/account/gmail/callback"]
    state = query["state"][0]

    async def fake_exchange(app, code, redirect_uri, **kwargs):
        assert code == "abc"
        return "refresh-xyz", "m@gmail.com"
    monkeypatch.setattr(gmail_accounts, "exchange_code", fake_exchange)

    resp = await client.get(f"/board/account/gmail/callback?code=abc&state={state}",
                            allow_redirects=False)
    assert resp.headers["Location"].endswith("gmail=connected")
    store = gmail_accounts.GmailAccounts(db, gmail_accounts.OAuthApp.from_env(ENV))
    assert store.token(user.id) == "refresh-xyz"
    # A state is used once.
    resp = await client.get(f"/board/account/gmail/callback?code=abc&state={state}",
                            allow_redirects=False)
    assert resp.headers["Location"].endswith("gmail=expired")


async def test_another_accounts_state_is_refused(db, as_member):
    client, _ = as_member
    state = OneTimeTokens(db).issue("gmail", user_id=1,
                                    ttl=account_api.GMAIL_STATE_TTL)
    resp = await client.get(f"/board/account/gmail/callback?code=x&state={state}",
                            allow_redirects=False)
    assert resp.headers["Location"].endswith("gmail=expired")


async def test_each_connected_mailbox_is_read_for_its_own_account(db, monkeypatch):
    import src.main as main

    app = gmail_accounts.OAuthApp.from_env(ENV)
    store = gmail_accounts.GmailAccounts(db, app)
    alive, dead = make_user(db, "a@x.fr"), make_user(db, "d@x.fr")
    UserRepository(db).set_chat_id(dead.id, "9")
    store.save(alive.id, "a@gmail.com", "ta")
    store.save(dead.id, "d@gmail.com", "td")
    read, told = [], []

    async def fake_sync(db_, client, llm, channel, config, paused, *, user_id):
        read.append((user_id, client._refresh_token))
        return MailOutcome(gmail_error=401 if user_id == dead.id else None)
    monkeypatch.setattr(main, "run_mail_sync", fake_sync)

    class Notifier:
        async def send_text(self, chat, text, reply_markup=None):
            told.append(chat)

    for _ in range(2):      # two hourly cycles
        await main.run_mail_sync_all(db, app, None, Notifier(),
                                     UserRepository(db), None)
    assert (alive.id, "ta") in read and (dead.id, "td") in read
    assert told == ["9"]                                # once, not every hour
    assert store.connected_ids() == [alive.id]
    assert store.get(alive.id)["last_ok_at"] is not None


def test_migration_50_lets_the_gmail_state_be_stored(db):
    OneTimeTokens(db).issue("gmail", user_id=1, ttl=account_api.GMAIL_STATE_TTL)
    with db._conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM one_time_tokens "
                            "WHERE purpose = 'gmail'").fetchone()[0] == 1
