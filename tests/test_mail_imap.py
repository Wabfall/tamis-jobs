"""Any mailbox through IMAP and an application password: the Gmail query
turned into SEARCH, read-only, the password encrypted, a refused login told
once."""
import imaplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime

import pytest
from aiohttp.test_utils import TestClient, TestServer
from cryptography.fernet import Fernet

from src.database import Database
from src.desk.api import add_routes
from src.mail import imap
from src.mail.gmail import GmailUnavailable
from src.mail.pipeline import IMAP_SYNC_KEY, MailOutcome
from src.users import UserRepository
from tests.user_fixtures import app_as, make_user

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def _raw(sender, subject, body, when, html=False, msgid="<a@x>"):
    message = EmailMessage()
    message["From"], message["Subject"] = sender, subject
    message["Message-ID"], message["Date"] = msgid, format_datetime(when)
    if html:
        message.set_content(body, subtype="html")
    else:
        message.set_content(body)
    return message.as_bytes()


class FakeImap:
    """Enough of `imaplib.IMAP4_SSL` to answer SEARCH and FETCH."""

    def __init__(self, messages, password="app-pass"):
        self.messages = messages          # uid -> (raw, sender, text)
        self.password = password
        self.commands = []
        self.literal = None
        self.readonly = None

    def login(self, user, password):
        if password != self.password:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")
        return "OK", [b""]

    def select(self, box, readonly=False):
        self.readonly = readonly
        return "OK", [b"3"]

    def uid(self, command, *args):
        self.commands.append((command, args, self.literal))
        if command == "SEARCH":
            literal, self.literal = self.literal, None
            if literal is None:
                key, value = args[-2], args[-1].strip('"')
            else:
                key, value = args[-1], literal.decode()
            hits = [uid for uid, (_, sender, text) in self.messages.items()
                    if (key == "FROM" and value in sender)
                    or (key == "TEXT" and value in text)]
            return "OK", [" ".join(hits).encode()]
        if command == "FETCH":
            return "OK", [(b"1 (BODY[] {1}", self.messages[args[0].decode()][0]), b")"]
        return "NO", [b""]

    def logout(self):
        return "BYE", [b""]


def _client(fake, password="app-pass"):
    return imap.ImapClient("imap.test", 993, "me@outlook.com", password,
                           connect=lambda: fake)


def test_the_gmail_query_is_read_back():
    senders, phrases, after, before = imap.parse_query(
        '(from:jobs@ats.io OR "Algolia" OR "Société Générale") after:1764849600 before:1764936000')
    assert senders == ["jobs@ats.io"]
    assert phrases == ["Algolia", "Société Générale"]
    assert after == datetime.fromtimestamp(1764849600, timezone.utc)
    assert before == datetime.fromtimestamp(1764936000, timezone.utc)


def test_hosts_are_guessed_from_the_address():
    assert imap.guess_host("me@hotmail.fr") == "outlook.office365.com"
    assert imap.guess_host("me@example.org") == "imap.example.org"
    assert imap.guess_host("") == ""


async def test_only_what_the_query_names_is_downloaded_read_only():
    fake = FakeImap({
        "10": (_raw("Algolia <no-reply@algolia.com>", "Votre candidature",
                    "Merci pour votre candidature chez Algolia.", NOW - timedelta(hours=2)),
               "no-reply@algolia.com", "Algolia"),
        "11": (_raw("Maman <m@x.fr>", "Dimanche", "Tu viens dimanche ?",
                    NOW - timedelta(hours=1), msgid="<b@x>"), "m@x.fr", "dimanche"),
        "12": (_raw("jobs@ats.io", "Entretien", "<p>Un entretien&nbsp;?</p>",
                    NOW - timedelta(hours=3), html=True, msgid="<c@x>"),
               "jobs@ats.io", ""),
    })
    after = int((NOW - timedelta(days=1)).timestamp())
    found = await _client(fake).fetch(f'(from:jobs@ats.io OR "Algolia") after:{after}')
    assert [m.message_id for m in found] == ["imap:<a@x>", "imap:<c@x>"]  # newest first
    assert found[1].body == "Un entretien ?"
    assert fake.readonly is True
    fetched = [args[0] for command, args, _ in fake.commands if command == "FETCH"]
    assert b"11" not in fetched and all(args[1] == "(BODY.PEEK[])"
                                       for c, args, _ in fake.commands if c == "FETCH")
    assert ("SINCE", "02-Dec-2026") == tuple(fake.commands[0][1][:2])


async def test_accents_go_through_a_utf8_literal():
    fake = FakeImap({"5": (_raw("rh@sg.fr", "Société Générale", "Bonjour",
                                NOW), "rh@sg.fr", "Société Générale")})
    found = await _client(fake).fetch('("Société Générale") after:1')
    assert len(found) == 1
    command, args, literal = fake.commands[0]
    assert args[:2] == ("CHARSET", "UTF-8") and args[-1] == "TEXT"
    assert literal == "Société Générale".encode()


async def test_the_window_is_cut_to_the_second_and_capped():
    old = NOW - timedelta(hours=5)
    fake = FakeImap({str(uid): (_raw("jobs@ats.io", "x", "y", NOW - timedelta(minutes=uid),
                                     msgid=f"<{uid}@x>"), "jobs@ats.io", "")
                     for uid in range(1, 6)} | {
        "99": (_raw("jobs@ats.io", "old", "y", old, msgid="<old@x>"), "jobs@ats.io", "")})
    client = _client(fake)
    after = int((NOW - timedelta(hours=1)).timestamp())
    found = await client.fetch(f"(from:jobs@ats.io) after:{after}", limit=3)
    assert len(found) == 3 and client.truncated
    assert "imap:<old@x>" not in {m.message_id for m in found}


async def test_no_term_no_search():
    fake = FakeImap({})
    assert await _client(fake).fetch("after:1") == []
    assert fake.commands == []


async def test_a_refused_login_says_401():
    with pytest.raises(GmailUnavailable) as caught:
        await _client(FakeImap({}), password="wrong").fetch('("Algolia")')
    assert caught.value.status == imap.REFUSED


# --- storage, routes, hourly loop ----------------------------------------------

@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "i.db"))


CIPHER = Fernet(Fernet.generate_key())


def test_the_password_is_stored_encrypted(db):
    store = imap.ImapAccounts(db, CIPHER)
    store.save(1, host="imap.test", port=993, username="me@x.fr", password="secret-pass")
    with db._conn() as conn:
        raw = conn.execute("SELECT password_enc FROM user_imap").fetchone()[0]
    assert "secret-pass" not in raw
    assert store.client_for(1)._password == "secret-pass"
    assert "password_enc" not in store.get(1)
    assert imap.ImapAccounts(db, Fernet(Fernet.generate_key())).client_for(1) is None


def test_the_key_alone_turns_imap_on():
    assert imap.cipher_from_env({}) is None
    assert imap.cipher_from_env({"GMAIL_TOKEN_KEY": "short"}) is None
    assert imap.cipher_from_env({"GMAIL_TOKEN_KEY": Fernet.generate_key().decode()})


@pytest.fixture
async def member(db, tmp_path):
    user = make_user(db, "m@exemple.fr", "Membre")
    app = app_as(db, user.id)
    add_routes(app, db, letters_dir=str(tmp_path / "letters"), imap_cipher=CIPHER)
    async with TestClient(TestServer(app)) as client:
        yield client, user


async def test_a_box_is_kept_only_once_the_login_worked(db, member, monkeypatch):
    client, user = member
    tried = []

    def fake_check(self):
        tried.append((self.host, self._password))
        if self._password != "goodpass":
            raise GmailUnavailable("refused", status=imap.REFUSED)
    monkeypatch.setattr(imap.ImapClient, "check", fake_check)

    resp = await client.post("/board/api/account/imap/connect",
                             json={"username": "me@hotmail.fr", "password": "bad"})
    assert resp.status == 400
    assert imap.ImapAccounts(db, CIPHER).get(user.id) is None
    resp = await client.post("/board/api/account/imap/connect",
                             json={"username": "me@hotmail.fr", "password": "good pass"})
    assert resp.status == 200
    assert tried[-1] == ("outlook.office365.com", "goodpass")   # spaces dropped
    account = (await (await client.get("/board/api/account")).json())["imap"]
    assert account["available"] and account["connection"]["username"] == "me@hotmail.fr"
    resp = await client.post("/board/api/account/imap/disconnect", json={})
    assert resp.status == 200 and imap.ImapAccounts(db, CIPHER).get(user.id) is None


async def test_each_box_is_read_with_its_own_window_and_a_refusal_told_once(db, monkeypatch):
    import src.main as main

    store = imap.ImapAccounts(db, CIPHER)
    alive, dead = make_user(db, "a@x.fr"), make_user(db, "d@x.fr")
    UserRepository(db).set_chat_id(dead.id, "9")
    store.save(alive.id, host="h", port=993, username="a@x.fr", password="pa")
    store.save(dead.id, host="h", port=993, username="d@x.fr", password="pd")
    read, told = [], []

    async def fake_sync(db_, client, llm, channel, config, paused, *, user_id, window=None):
        read.append((user_id, client._password, window))
        return MailOutcome(gmail_error=imap.REFUSED if user_id == dead.id else None)
    monkeypatch.setattr(main, "run_mail_sync", fake_sync)

    class Notifier:
        async def send_text(self, chat, text, reply_markup=None):
            told.append(chat)

    for _ in range(2):
        await main.run_imap_sync_all(db, CIPHER, None, Notifier(), UserRepository(db), None)
    assert (alive.id, "pa", IMAP_SYNC_KEY) in read and (dead.id, "pd", IMAP_SYNC_KEY) in read
    assert told == ["9"]
    assert store.connected_ids() == [alive.id]
