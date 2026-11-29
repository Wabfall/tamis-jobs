import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from src.auth.tokens import OneTimeTokens, hash_token, new_token
from src.database import Database


class Clock:
    def __init__(self):
        self.now = datetime(2026, 9, 21, 12, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "tokens.db"))


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def tokens(db, clock):
    return OneTimeTokens(db, clock=clock)


def test_new_tokens_are_long_and_unique():
    token = new_token()
    assert len(token) >= 43
    assert new_token() != token


def test_the_hash_is_sha256_in_hex():
    assert hash_token("abc") == hashlib.sha256(b"abc").hexdigest()


def test_an_invitation_is_consumed_once(tokens):
    token = tokens.issue("invite", email="Bob@Example.com", created_by=1,
                         ttl=timedelta(days=7))

    row = tokens.consume(token, "invite")

    assert row["email"] == "bob@example.com"
    assert row["created_by"] == 1 and row["used_at"] is not None
    assert tokens.consume(token, "invite") is None


def test_only_the_hash_is_stored(tokens, db):
    token = tokens.issue("invite", email="b@example.com", ttl=timedelta(days=7))

    with db._conn() as conn:
        row = dict(conn.execute("SELECT * FROM one_time_tokens").fetchone())

    assert row["token_hash"] == hash_token(token)
    assert token not in [str(v) for v in row.values()]


def test_an_expired_token_is_refused(tokens, clock):
    token = tokens.issue("invite", email="b@example.com", ttl=timedelta(days=7))
    clock.now += timedelta(days=7, seconds=1)

    assert tokens.peek(token, "invite") is None
    assert tokens.consume(token, "invite") is None


def test_a_token_is_bound_to_its_purpose(tokens):
    token = tokens.issue("reset", user_id=1, ttl=timedelta(days=7))

    assert tokens.consume(token, "invite") is None
    assert tokens.consume(token, "reset")["user_id"] == 1


def test_peek_does_not_consume(tokens):
    token = tokens.issue("invite", email="b@example.com", ttl=timedelta(days=7))

    assert tokens.peek(token, "invite")["email"] == "b@example.com"
    assert tokens.consume(token, "invite") is not None


@pytest.mark.parametrize("purpose, kwargs", [
    ("invite", {}),                       # an invitation carries an address
    ("reset", {"email": "b@example.com"}),  # a reset, an account
    ("telegram", {}),
    ("autre", {"user_id": 1}),
])
def test_issue_checks_what_each_purpose_needs(tokens, purpose, kwargs):
    with pytest.raises(ValueError):
        tokens.issue(purpose, ttl=timedelta(minutes=15), **kwargs)


def test_an_unknown_token_is_none(tokens):
    assert tokens.consume("inconnu", "invite") is None
    assert tokens.consume("", "invite") is None


@pytest.mark.parametrize("bad", [None, "", 12345, b"x"])
def test_a_non_string_token_is_refused_not_crashed(tokens, bad):
    assert tokens.peek(bad, "invite") is None
    assert tokens.consume(bad, "invite") is None


def test_issue_rejects_a_non_positive_ttl(tokens):
    with pytest.raises(ValueError):
        tokens.issue("invite", email="b@example.com", ttl=timedelta(seconds=-10))
    with pytest.raises(ValueError):
        tokens.issue("invite", email="b@example.com", ttl=timedelta(0))


def test_concurrent_consumption_succeeds_exactly_once(db):
    """The pattern's classic flaw: SELECT then UPDATE would let two winners
    through if two requests arrive at the same time. Here it is a single
    conditional UPDATE, checked here with real concurrent threads rather than
    assumed."""
    tokens = OneTimeTokens(db)
    token = tokens.issue("invite", email="b@example.com", ttl=timedelta(days=7))

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(lambda _: tokens.consume(token, "invite"),
                                 range(16)))

    winners = [r for r in results if r is not None]
    assert len(winners) == 1


def test_a_naive_clock_is_rejected(db):
    """issue()/consume() require a time-zone-aware clock: a naive clock would
    be silently reinterpreted as local time by astimezone(), an offset that
    would only show in use."""
    tokens = OneTimeTokens(db, clock=lambda: datetime(2026, 9, 21, 12))

    with pytest.raises(ValueError):
        tokens.issue("invite", email="b@example.com", ttl=timedelta(days=7))
