""""Sign in with Microsoft": the consent, the box kept as IMAP signing in
with a refresh token (XOAUTH2), the token Microsoft rotates kept, a dead
grant told like a refused password."""
import base64
import io
import json
import urllib.error
from urllib.parse import parse_qs, urlparse

import pytest
from aiohttp.test_utils import TestClient, TestServer
from cryptography.fernet import Fernet

from src.auth.tokens import OneTimeTokens
from src.database import Database
from src.desk.api import add_routes
from src.mail import imap, microsoft
from src.mail.gmail import GmailUnavailable
from tests.user_fixtures import app_as, make_user

CIPHER = Fernet(Fernet.generate_key())
APP = microsoft.MicrosoftApp("ms-id", "ms-secret")


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "m.db"))


def test_off_without_its_client():
    assert microsoft.MicrosoftApp.from_env({}) is None
    assert microsoft.MicrosoftApp.from_env({"MS_MAIL_CLIENT_ID": "a", "MS_MAIL_CLIENT_SECRET": "b"})


def test_the_consent_asks_imap_and_a_refresh_token():
    url = APP.consent_url("https://b/cb", "st")
    query = parse_qs(urlparse(url).query)
    assert "IMAP.AccessAsUser.All" in query["scope"][0] and "offline_access" in query["scope"][0]
    assert query["state"] == ["st"] and query["redirect_uri"] == ["https://b/cb"]


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_refresh_keeps_the_rotated_token_and_reports_a_dead_grant():
    def ok(request, timeout):
        return Answer(json.dumps({"access_token": "acc", "refresh_token": "r2"}).encode())
    assert APP.refresh("r1", opener=ok) == ("acc", "r2")

    def dead(request, timeout):
        raise urllib.error.HTTPError(microsoft.TOKEN_URL, 400, "invalid_grant", {}, None)
    with pytest.raises(GmailUnavailable) as caught:
        APP.refresh("r1", opener=dead)
    assert caught.value.status == microsoft.REFUSED


class FakeConn:
    def __init__(self):
        self.auth = None

    def authenticate(self, mechanism, callback):
        self.auth = (mechanism, callback(b""))
        return "OK", [b""]

    def login(self, *a):
        raise AssertionError("no password for a Microsoft box")

    def select(self, box, readonly=False):
        return "OK", [b"0"]

    def logout(self):
        return "BYE", [b""]


def test_a_microsoft_box_signs_in_with_xoauth2_and_keeps_the_new_token(db, monkeypatch):
    store = imap.ImapAccounts(db, CIPHER, APP)
    store.save(1, host=microsoft.IMAP_HOST, port=993, username="me@outlook.com",
               password="r1", auth="microsoft")
    monkeypatch.setattr(microsoft.MicrosoftApp, "refresh", lambda self, token: ("acc-" + token, "r2"))
    client = store.client_for(1)
    conn = FakeConn()
    client._connect = lambda: conn
    client.check()
    assert conn.auth == ("XOAUTH2", b"user=me@outlook.com\x01auth=Bearer acc-r1\x01\x01")
    assert imap.ImapAccounts(db, CIPHER, APP).client_for(1)._oauth is not None
    with db._conn() as c:
        stored = c.execute("SELECT password_enc, auth FROM user_imap").fetchone()
    assert CIPHER.decrypt(stored["password_enc"].encode()) == b"r2" and stored["auth"] == "microsoft"
    assert store.get(1)["auth"] == "microsoft"
    # Without the Microsoft client on the server, the box cannot sign in.
    assert imap.ImapAccounts(db, CIPHER).client_for(1) is None


def test_the_providers_say_what_they_ask_for():
    assert imap.provider_of("a@hotmail.fr")["kind"] == "oauth-microsoft"
    assert imap.provider_of("a@gmail.com")["kind"] == "oauth-google"
    icloud = imap.provider_of("a@icloud.com")
    assert icloud["kind"] == "app" and icloud["help_url"].startswith("https://") and icloud["host"] == "imap.mail.me.com"
    assert imap.provider_of("a@orange.fr")["kind"] == "regular"


def _id_token(claims):
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return "h." + body + ".s"


@pytest.fixture
async def member(db, tmp_path):
    user = make_user(db, "m@exemple.fr", "Membre")
    app = app_as(db, user.id)
    add_routes(app, db, letters_dir=str(tmp_path / "l"), imap_cipher=CIPHER,
               microsoft_app=APP, public_origin="https://board.test")
    async with TestClient(TestServer(app)) as client:
        yield client, user


async def test_sign_in_with_microsoft_keeps_the_box(db, member, monkeypatch):
    client, user = member
    account = await (await client.get("/board/api/account")).json()
    assert account["imap"]["microsoft"] is True
    resp = await client.get("/board/account/microsoft/connect", allow_redirects=False)
    location = resp.headers["Location"]
    assert location.startswith(microsoft.AUTH_URL)
    state = parse_qs(urlparse(location).query)["state"][0]
    assert parse_qs(urlparse(location).query)["redirect_uri"] == ["https://board.test/board/account/microsoft/callback"]

    async def fake_exchange(app, code, redirect_uri, session=None):
        assert code == "abc"
        return "refresh-1", "me@outlook.com"
    monkeypatch.setattr(microsoft, "exchange_code", fake_exchange)
    resp = await client.get(f"/board/account/microsoft/callback?code=abc&state={state}",
                            allow_redirects=False)
    assert resp.headers["Location"].endswith("mail=connected")
    box = imap.ImapAccounts(db, CIPHER).get(user.id)
    assert box["username"] == "me@outlook.com" and box["auth"] == "microsoft"
    assert box["host"] == microsoft.IMAP_HOST


async def test_another_accounts_state_is_refused(db, member):
    client, _ = member
    other = make_user(db, "o@x.fr", "O")
    state = OneTimeTokens(db).issue("gmail", user_id=other.id, ttl=__import__("datetime").timedelta(minutes=5))
    resp = await client.get(f"/board/account/microsoft/callback?code=x&state={state}", allow_redirects=False)
    assert resp.headers["Location"].endswith("mail=expired")


def test_the_id_token_gives_the_address():
    assert microsoft._claims(_id_token({"email": "a@live.fr"}))["email"] == "a@live.fr"
    assert microsoft._claims("garbage") == {}
