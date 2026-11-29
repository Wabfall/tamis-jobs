"""Linking a Telegram chat to an account, through a single-use token."""
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest

from src.auth.tokens import OneTimeTokens
from src.database import Database
from src.telegram_link import LINK_TTL, LinkOutcome, issue_link, redeem_link, seed_owner_chat_id
from src.users import OWNER_USER_ID, UserRepository
from tests.telegram_fixtures import expire_token, member, owner


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "t.db"))


@pytest.fixture
def users(db):
    return UserRepository(db)


@pytest.fixture
def tokens(db):
    return OneTimeTokens(db)


def _token_of(link: dict) -> str:
    return parse_qs(urlparse(link["url"]).query)["start"][0]


def test_the_link_opens_the_bot_with_a_start_token(users, tokens):
    alice = member(users, "alice@example.com")
    now = datetime(2026, 9, 21, 12, 0, tzinfo=timezone.utc)

    link = issue_link(tokens, alice, "JobHunterBot", now=now)

    assert link["url"].startswith("https://t.me/JobHunterBot?start=")
    assert link["expires_at"] == "2026-09-21T12:15:00+00:00"
    assert LINK_TTL == timedelta(minutes=15)


def test_the_token_fits_telegram_s_deep_link_rules(users, tokens):
    """Telegram only accepts [A-Za-z0-9_-] in `start`, 64 characters at most."""
    token = _token_of(issue_link(tokens, member(users, "a@example.com"), "B"))

    assert 1 <= len(token) <= 64
    assert re.fullmatch(r"[A-Za-z0-9_-]+", token)


def test_redeeming_links_the_chat_to_the_account(users, tokens):
    alice = member(users, "alice@example.com")
    token = _token_of(issue_link(tokens, alice, "B"))

    outcome, linked = redeem_link(users, tokens, token, "77")

    assert outcome is LinkOutcome.LINKED
    assert linked.id == alice.id
    assert users.get_by_chat_id("77").id == alice.id


def test_a_token_works_only_once(users, tokens):
    alice = member(users, "alice@example.com")
    token = _token_of(issue_link(tokens, alice, "B"))
    redeem_link(users, tokens, token, "77")
    users.set_chat_id(alice.id, None)

    outcome, _ = redeem_link(users, tokens, token, "77")

    assert outcome is LinkOutcome.INVALID
    assert users.get(alice.id).telegram_chat_id is None


def test_an_expired_token_is_refused(db, users, tokens):
    alice = member(users, "alice@example.com")
    token = _token_of(issue_link(tokens, alice, "B"))
    expire_token(db, token)

    outcome, _ = redeem_link(users, tokens, token, "77")

    assert outcome is LinkOutcome.INVALID
    assert users.get(alice.id).telegram_chat_id is None


def test_an_unknown_token_is_refused(users, tokens):
    outcome, user = redeem_link(users, tokens, "n-importe-quoi", "77")

    assert outcome is LinkOutcome.INVALID
    assert user is None


def test_a_chat_already_linked_to_another_account_is_refused(users, tokens):
    alice = member(users, "alice@example.com", chat_id="77")
    bob = member(users, "bob@example.com")

    outcome, _ = redeem_link(users, tokens,
                             _token_of(issue_link(tokens, bob, "B")), "77")

    assert outcome is LinkOutcome.TAKEN
    assert users.get(bob.id).telegram_chat_id is None
    assert users.get(alice.id).telegram_chat_id == "77"


def test_a_chat_held_by_a_deactivated_account_is_refused_too(users, tokens):
    """`get_by_chat_id` does not see disabled accounts, but the UNIQUE
    constraint does: the refusal must be clean, not an IntegrityError."""
    alice = member(users, "alice@example.com", chat_id="77")
    users.set_active(alice.id, False)
    bob = member(users, "bob@example.com")

    outcome, _ = redeem_link(users, tokens,
                             _token_of(issue_link(tokens, bob, "B")), "77")

    assert outcome is LinkOutcome.TAKEN
    assert users.get(bob.id).telegram_chat_id is None


def test_relinking_the_same_chat_to_the_same_account_is_harmless(users, tokens):
    alice = member(users, "alice@example.com", chat_id="77")

    outcome, user = redeem_link(users, tokens,
                                _token_of(issue_link(tokens, alice, "B")), "77")

    assert outcome is LinkOutcome.ALREADY
    assert user.id == alice.id


def test_a_token_for_a_deactivated_account_links_nothing(users, tokens):
    alice = member(users, "alice@example.com")
    token = _token_of(issue_link(tokens, alice, "B"))
    users.set_active(alice.id, False)

    outcome, _ = redeem_link(users, tokens, token, "77")

    assert outcome is LinkOutcome.INACTIVE
    assert users.get(alice.id).telegram_chat_id is None


def test_linking_from_a_new_phone_moves_the_account(users, tokens):
    alice = member(users, "alice@example.com", chat_id="77")

    outcome, _ = redeem_link(users, tokens,
                             _token_of(issue_link(tokens, alice, "B")), "88")

    assert outcome is LinkOutcome.LINKED
    assert users.get_by_chat_id("77") is None
    assert users.get_by_chat_id("88").id == alice.id


def test_the_owner_is_seeded_from_the_old_chat_id(db, users):
    owner(users, chat_id=None)

    assert seed_owner_chat_id(db, users, "42") is True
    assert users.get(OWNER_USER_ID).telegram_chat_id == "42"


def test_seeding_never_overwrites_a_linked_owner(db, users):
    owner(users, chat_id="77")

    assert seed_owner_chat_id(db, users, "42") is False
    assert users.get(OWNER_USER_ID).telegram_chat_id == "77"


def test_seeding_happens_once_so_that_unlinking_sticks(db, users):
    """Unlinked from /preferences, account #1 must not find itself relinked at
    the next restart by an environment variable."""
    owner(users, chat_id=None)
    seed_owner_chat_id(db, users, "42")
    users.set_chat_id(OWNER_USER_ID, None)

    assert seed_owner_chat_id(db, users, "42") is False
    assert users.get(OWNER_USER_ID).telegram_chat_id is None


@pytest.mark.parametrize("empty", ["", "   ", None])
def test_an_empty_chat_id_seeds_nothing(db, users, empty):
    owner(users, chat_id=None)

    assert seed_owner_chat_id(db, users, empty) is False
    assert users.get(OWNER_USER_ID).telegram_chat_id is None


def test_seeding_steps_aside_when_the_chat_belongs_to_someone_else(db, users):
    owner(users, chat_id=None)
    bob = member(users, "bob@example.com", chat_id="42")

    assert seed_owner_chat_id(db, users, "42") is False
    assert users.get(OWNER_USER_ID).telegram_chat_id is None
    assert users.get(bob.id).telegram_chat_id == "42"
