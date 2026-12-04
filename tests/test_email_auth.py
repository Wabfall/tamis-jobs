"""Password reset by email and address confirmation (2026-11-30)."""
import smtplib

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src.auth.emails import MAILER, VERIFY_TTL
from src.auth.middleware import auth_middleware
from src.auth.pages import RESET_SENDER
from src.auth.pages import add_routes as add_auth_routes
from src.auth.tokens import OneTimeTokens
from src.database import Database
from src.desk import account_api
from src.desk.api import add_routes
from src.mailer import MailError, Mailer
from src.users import UserRepository
from tests.user_fixtures import PASSWORD, app_as, make_user


class FakeMailer:
    configured = True

    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    async def send(self, to, subject, text):
        if self.fail:
            raise MailError("SMTPServerDisconnected from smtp.test:587")
        self.sent.append((to, subject, text))


def link_in(text: str) -> str:
    return next(word for word in text.split() if "/board/" in word)


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "mail.db"))


@pytest.fixture
async def site(db):
    """The public pages, with a mailer and a Telegram sender."""
    app = web.Application(middlewares=[auth_middleware])
    add_auth_routes(app, db)
    mailer = FakeMailer()
    app[MAILER] = mailer
    telegram = []

    async def sender(user, url):
        telegram.append((user.id, url))
    app[RESET_SENDER] = sender
    async with TestClient(TestServer(app)) as client:
        origin = f"http://{client.server.host}:{client.server.port}"
        yield client, mailer, telegram, origin


# --- the mailer ------------------------------------------------------------------

def test_the_mailer_needs_a_host_and_a_sender():
    assert not Mailer.from_env({}).configured
    assert not Mailer.from_env({"SMTP_HOST": "smtp.test"}).configured
    mailer = Mailer.from_env({"SMTP_HOST": "smtp.test",
                              "SMTP_FROM": "Tamis <no-reply@tamis.test>"})
    assert mailer.configured and mailer.port == 587
    assert Mailer.from_env({"SMTP_HOST": "h", "SMTP_FROM": "a@b.c",
                            "SMTP_SECURITY": "ssl"}).port == 465
    assert "no-reply@tamis.test" in mailer.describe()


def test_the_message_names_its_sender_and_recipient():
    msg = Mailer(host="h", sender="Tamis <no-reply@tamis.test>").message(
        "a@b.c", "Sujet", "Corps")
    assert msg["From"] == "Tamis <no-reply@tamis.test>"
    assert msg["To"] == "a@b.c" and msg["Subject"] == "Sujet"
    assert msg["Message-ID"].endswith("@tamis.test>")


async def test_a_sending_failure_never_carries_the_password(monkeypatch):
    class Refusing:
        def __init__(self, *a, **k):
            raise smtplib.SMTPAuthenticationError(535, b"bad secret-password")

    monkeypatch.setattr(smtplib, "SMTP", Refusing)
    mailer = Mailer(host="smtp.test", username="u", password="secret-password",
                    sender="a@b.c")
    with pytest.raises(MailError) as caught:
        await mailer.send("x@y.z", "s", "t")
    assert "secret-password" not in str(caught.value)


def test_links_are_https_on_the_public_host_whatever_the_origin_says():
    from aiohttp.test_utils import make_mocked_request
    from src.auth.emails import link_base
    from src.desk.account_api import PUBLIC_ORIGIN

    headers = {"Host": "board.chevrollier.dev",
               "Origin": "http://board.chevrollier.dev"}
    bare = web.Application()
    request = make_mocked_request("POST", "/board/forgot", headers=headers, app=bare)
    assert link_base(request) == "https://board.chevrollier.dev"
    configured = web.Application()
    configured[PUBLIC_ORIGIN] = "https://board.example/"
    request = make_mocked_request("POST", "/board/forgot", headers=headers,
                                  app=configured)
    assert link_base(request) == "https://board.example"


# --- forgotten password ------------------------------------------------------------

async def test_the_reset_link_goes_by_email(db, site):
    client, mailer, telegram, origin = site
    user = make_user(db, "a@exemple.fr", "Aaditya")
    UserRepository(db).set_chat_id(user.id, "77")

    resp = await client.post("/board/forgot", data={"email": "A@exemple.fr"},
                             headers={"Origin": origin}, allow_redirects=False)

    assert resp.headers["Location"].endswith("error=sent")
    assert telegram == []                     # email first
    (to, subject, text), = mailer.sent
    assert to == "a@exemple.fr" and "Aaditya" in text
    url = link_in(text)
    # Built on the host the request reached (plain http: a local board).
    assert url.startswith(f"http://{client.server.host}:{client.server.port}/board/reset/")
    assert OneTimeTokens(db).peek(url.rsplit("/", 1)[1], "reset")["user_id"] == user.id


async def test_no_mailer_falls_back_on_telegram(db, site):
    client, mailer, telegram, origin = site
    client.server.app[MAILER] = None
    user = make_user(db, "b@exemple.fr")
    UserRepository(db).set_chat_id(user.id, "77")

    await client.post("/board/forgot", data={"email": "b@exemple.fr"},
                      headers={"Origin": origin}, allow_redirects=False)

    assert mailer.sent == [] and telegram[0][0] == user.id


async def test_an_unknown_or_inactive_address_gets_the_same_answer_and_no_mail(db, site):
    client, mailer, _, origin = site
    inactive = make_user(db, "off@exemple.fr")
    UserRepository(db).set_active(inactive.id, False)
    for email in ("nobody@exemple.fr", "off@exemple.fr"):
        resp = await client.post("/board/forgot", data={"email": email},
                                 headers={"Origin": origin}, allow_redirects=False)
        assert resp.headers["Location"].endswith("error=sent")
    assert mailer.sent == []


async def test_a_failed_email_still_answers_the_same(db, site):
    client, _, _, origin = site
    client.server.app[MAILER] = FakeMailer(fail=True)
    make_user(db, "c@exemple.fr")
    resp = await client.post("/board/forgot", data={"email": "c@exemple.fr"},
                             headers={"Origin": origin}, allow_redirects=False)
    assert resp.headers["Location"].endswith("error=sent")


# --- confirmation ------------------------------------------------------------------

async def test_a_confirmation_link_confirms_once(db, site):
    client, *_ = site
    user = make_user(db, "d@exemple.fr")
    token = OneTimeTokens(db).issue("verify", email=user.email, user_id=user.id, ttl=VERIFY_TTL)

    resp = await client.get(f"/board/verify/{token}", allow_redirects=False)
    assert resp.headers["Location"].endswith("error=verified")
    assert UserRepository(db).get(user.id).email_verified_at

    again = await client.get(f"/board/verify/{token}", allow_redirects=False)
    assert again.headers["Location"].endswith("error=expired")


async def test_a_link_for_a_former_address_confirms_nothing(db, site):
    client, *_ = site
    user = make_user(db, "e@exemple.fr")
    token = OneTimeTokens(db).issue("verify", email="old@exemple.fr", user_id=user.id,
                                   ttl=VERIFY_TTL)

    resp = await client.get(f"/board/verify/{token}", allow_redirects=False)

    assert resp.headers["Location"].endswith("error=expired")
    assert UserRepository(db).get(user.id).email_verified_at is None


def test_the_confirmation_page_is_public():
    from src.auth.middleware import is_public
    assert is_public("/board/verify/abc")


async def test_accepting_an_invitation_sends_a_confirmation(db, site):
    client, mailer, _, origin = site
    token = OneTimeTokens(db).issue("invite", email="new@exemple.fr", ttl=VERIFY_TTL)

    resp = await client.post(f"/board/invitation/{token}", data={
        "display_name": "Nouveau", "password": PASSWORD, "password2": PASSWORD},
        headers={"Origin": origin}, allow_redirects=False)

    assert resp.status == 303
    (to, subject, text), = mailer.sent
    assert to == "new@exemple.fr" and "/board/verify/" in link_in(text)


def test_a_changed_owner_address_loses_its_confirmation(db):
    from src.auth.passwords import hash_password
    from src.users import OWNER_USER_ID, ensure_owner
    users = UserRepository(db)
    env = {"OWNER_EMAIL": "owner@exemple.fr", "OWNER_PASSWORD_HASH": hash_password("x" * 12)}
    ensure_owner(db, env)
    users.mark_email_verified(OWNER_USER_ID, "owner@exemple.fr")
    ensure_owner(db, env)
    assert users.get(OWNER_USER_ID).email_verified_at
    ensure_owner(db, {**env, "OWNER_EMAIL": "new-owner@exemple.fr"})
    assert users.get(OWNER_USER_ID).email_verified_at is None


# --- my account --------------------------------------------------------------------

@pytest.fixture
async def account(db, tmp_path):
    account_api._LAST_VERIFY_SENT.clear()
    user = make_user(db, "m@exemple.fr", "Membre")
    app = app_as(db, user.id)
    add_routes(app, db, letters_dir=str(tmp_path / "letters"),
               public_origin="https://board.test")
    mailer = FakeMailer()
    app[MAILER] = mailer
    async with TestClient(TestServer(app)) as client:
        yield client, user, mailer


async def test_the_account_says_whether_the_address_is_confirmed(account):
    client, user, _ = account
    body = await (await client.get("/board/api/account")).json()
    assert body["email_verified_at"] is None and body["mail_available"] is True


async def test_asking_for_a_confirmation_sends_one_then_waits(account):
    client, user, mailer = account

    first = await client.post("/board/api/account/verify-email", json={})
    second = await client.post("/board/api/account/verify-email", json={})

    assert first.status == 200 and second.status == 429
    (to, _, text), = mailer.sent
    assert to == user.email
    assert link_in(text).startswith("https://board.test/board/verify/")


async def test_no_mailer_says_so(account):
    client, _, _ = account
    client.server.app[MAILER] = None
    resp = await client.post("/board/api/account/verify-email", json={})
    assert resp.status == 503
