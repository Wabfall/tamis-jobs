import pytest

import src.users as users_module
from src.auth.passwords import hash_password
from src.database import Database
from src.users import (OWNER_USER_ID, PLACEHOLDER_EMAIL, UserRepository,
                       ensure_owner)

PASSWORD = "un mot de passe assez long"


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "users.db"))


@pytest.fixture
def repo(db):
    return UserRepository(db)


def test_a_created_user_reads_back(repo):
    user = repo.create("  Alice@Example.COM ", " Alice ", PASSWORD)

    assert user.id == 2                      # #1 already exists
    assert user.email == "alice@example.com"
    assert user.display_name == "Alice"
    assert (user.is_admin, user.is_active) == (False, True)
    assert user.llm_budget_eur_month == 2.0
    assert user.telegram_chat_id is None and user.last_login_at is None
    assert repo.get(user.id) == user
    assert repo.get_by_email("ALICE@example.com") == user


def test_an_email_is_used_only_once(repo):
    repo.create("alice@example.com", "Alice", PASSWORD)

    with pytest.raises(ValueError):
        repo.create("Alice@Example.com", "Autre", PASSWORD)


@pytest.mark.parametrize("email, name", [("sans-arobase", "A"), ("a@b.fr", "  ")])
def test_create_refuses_a_bad_address_or_a_blank_name(repo, email, name):
    with pytest.raises(ValueError):
        repo.create(email, name, PASSWORD)


@pytest.mark.parametrize("email", [
    "@",                    # ni local ni domaine
    "a@",                   # domaine vide
    "@b.fr",                # local vide
    "a@b@c.fr",             # two at signs
    "g@h\nX",               # line break: would end up in an SMTP header
    "a b@c.fr",             # espace interne
])
def test_create_refuses_malformed_addresses(repo, email):
    with pytest.raises(ValueError):
        repo.create(email, "A", PASSWORD)


def test_create_refuses_a_short_password(repo):
    with pytest.raises(ValueError):
        repo.create("a@b.fr", "A", "trop court")


def test_set_password_refuses_a_short_password(repo):
    user = repo.create("a@b.fr", "A", PASSWORD)

    with pytest.raises(ValueError):
        repo.set_password(user.id, "court")


def test_verify_accepts_the_right_password_only(repo):
    user = repo.create("alice@example.com", "Alice", PASSWORD)

    assert repo.verify("ALICE@example.com", PASSWORD) == user
    assert repo.verify("alice@example.com", "mauvais mot de passe") is None
    assert repo.verify("inconnu@example.com", PASSWORD) is None


def test_verify_refuses_a_non_string_email(repo):
    """Same guard as `verify_password` (Task 1): a non-str email must not
    crash, only fail."""
    assert repo.verify(None, PASSWORD) is None


def test_an_inactive_user_cannot_log_in(repo):
    user = repo.create("alice@example.com", "Alice", PASSWORD)
    repo.set_active(user.id, False)

    assert repo.verify("alice@example.com", PASSWORD) is None


def test_the_owner_cannot_log_in_before_the_environment_configures_him(repo):
    assert repo.verify(PLACEHOLDER_EMAIL, "") is None
    assert repo.verify(PLACEHOLDER_EMAIL, "!") is None


def test_an_unknown_inactive_and_illegible_account_all_pay_the_decoy(repo, monkeypatch):
    """Locks the channel closed by `_decoy_hash`: an unknown email, a disabled
    account and account #1 not yet configured (hash `!`, not argon2) must all
    three do exactly the same computation, or the response time tells the three
    cases apart. Spies on `verify_password` rather than timing: a timed test
    would be flaky."""
    user = repo.create("alice@example.com", "Alice", PASSWORD)
    repo.set_active(user.id, False)

    calls = []
    original = users_module.verify_password

    def spy(hash_, pw):
        calls.append(hash_)
        return original(hash_, pw)

    monkeypatch.setattr(users_module, "verify_password", spy)

    repo.verify("inconnu@example.com", "x")
    repo.verify("alice@example.com", "x")           # inactif
    repo.verify(PLACEHOLDER_EMAIL, "x")              # hash "!" illisible

    assert len(calls) == 3
    decoy = users_module._decoy_hash()
    assert calls == [decoy, decoy, decoy]


def test_set_password_changes_what_verifies(repo):
    user = repo.create("alice@example.com", "Alice", PASSWORD)
    repo.set_password(user.id, "un tout nouveau mot de passe")

    assert repo.verify("alice@example.com", PASSWORD) is None
    assert repo.verify("alice@example.com", "un tout nouveau mot de passe") == repo.get(user.id)


def test_flags_budget_chat_and_login(repo):
    user = repo.create("alice@example.com", "Alice", PASSWORD)
    repo.set_admin(user.id, True)
    repo.set_budget(user.id, 5.5)
    repo.set_chat_id(user.id, "42")
    repo.touch_login(user.id)

    again = repo.get(user.id)
    assert again.is_admin is True
    assert again.llm_budget_eur_month == 5.5
    assert again.last_login_at is not None
    assert repo.get_by_chat_id("42") == again

    repo.set_active(user.id, False)
    assert repo.get_by_chat_id("42") is None        # actifs seulement

    with pytest.raises(ValueError):
        repo.set_budget(user.id, -1)


def test_set_budget_refuses_infinite_nan_and_non_numeric(repo):
    user = repo.create("a@example.com", "A", PASSWORD)

    with pytest.raises(ValueError):
        repo.set_budget(user.id, float("inf"))
    with pytest.raises(ValueError):
        repo.set_budget(user.id, float("nan"))
    with pytest.raises(ValueError):
        repo.set_budget(user.id, "pas un nombre")

    # a numeric string stays accepted (HTML form): the conversion must come
    # before the check, not crash before it.
    repo.set_budget(user.id, "7.5")
    assert repo.get(user.id).llm_budget_eur_month == 7.5


def test_two_users_cannot_share_a_telegram_chat(repo):
    a = repo.create("a@example.com", "A", PASSWORD)
    b = repo.create("b@example.com", "B", PASSWORD)
    repo.set_chat_id(a.id, "42")

    with pytest.raises(ValueError):
        repo.set_chat_id(b.id, "42")


def test_list_all_and_list_active(repo):
    a = repo.create("a@example.com", "A", PASSWORD)
    b = repo.create("b@example.com", "B", PASSWORD)
    repo.set_active(b.id, False)

    assert [u.id for u in repo.list_all()] == [OWNER_USER_ID, a.id, b.id]
    assert [u.id for u in repo.list_active()] == [OWNER_USER_ID, a.id]


def test_delete_cascades_to_sessions(repo, db):
    user = repo.create("a@example.com", "A", PASSWORD)
    other = repo.create("b@example.com", "B", PASSWORD)
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, expires_at)"
            " VALUES ('h', ?, 'x', 'y')", (user.id,))
        # user_id ON DELETE CASCADE: this token belongs to the deleted account.
        conn.execute(
            "INSERT INTO one_time_tokens"
            " (token_hash, purpose, user_id, created_by, expires_at)"
            " VALUES ('t1', 'reset', ?, NULL, 'y')", (user.id,))
        # created_by ON DELETE SET NULL: this token belongs to another account,
        # the deleted one only issued it.
        conn.execute(
            "INSERT INTO one_time_tokens"
            " (token_hash, purpose, user_id, created_by, expires_at)"
            " VALUES ('t2', 'invite', ?, ?, 'y')", (other.id, user.id))

    repo.delete(user.id)

    assert repo.get(user.id) is None
    with db._conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM one_time_tokens WHERE token_hash = 't1'"
        ).fetchone()[0] == 0
        survivor = conn.execute(
            "SELECT created_by FROM one_time_tokens WHERE token_hash = 't2'"
        ).fetchone()
        assert survivor is not None and survivor["created_by"] is None


def test_the_owner_cannot_be_deleted(repo):
    with pytest.raises(ValueError):
        repo.delete(OWNER_USER_ID)


def test_ensure_owner_gives_the_owner_his_credentials(repo, db):
    env = {"OWNER_EMAIL": " Camille@Example.com ",
           "OWNER_PASSWORD_HASH": hash_password(PASSWORD)}

    message = ensure_owner(db, env)

    owner = repo.verify("camille@example.com", PASSWORD)
    assert owner is not None and owner.id == OWNER_USER_ID and owner.is_admin
    assert "environment" in message


def test_ensure_owner_strips_the_quotes_compose_may_leave(repo, db):
    env = {"OWNER_EMAIL": "e@example.com",
           "OWNER_PASSWORD_HASH": "'" + hash_password(PASSWORD) + "'"}

    ensure_owner(db, env)

    assert repo.verify("e@example.com", PASSWORD) is not None


def test_ensure_owner_without_environment_changes_nothing(repo, db):
    message = ensure_owner(db, {})

    assert repo.get(OWNER_USER_ID).email == PLACEHOLDER_EMAIL
    assert "missing" in message


def test_ensure_owner_does_not_lie_when_the_owner_row_is_gone(repo, db):
    """Proof by execution: if row id=1 no longer exists, the UPDATE touches 0
    rows. The message must say so, not announce success."""
    with db._conn() as conn:
        conn.execute("DELETE FROM users WHERE id = ?", (OWNER_USER_ID,))

    message = ensure_owner(db, {"OWNER_EMAIL": "e@example.com",
                                "OWNER_PASSWORD_HASH": hash_password(PASSWORD)})

    assert repo.get(OWNER_USER_ID) is None
    assert "nobody can sign in" in message


def test_ensure_owner_does_not_crash_when_the_email_is_already_taken(repo, db):
    """The most expensive test to miss: without the `try/except`, a database
    where OWNER_EMAIL already belongs to another account would crash every
    startup — restart loop, board unavailable."""
    repo.create("e@example.com", "Autre", PASSWORD)

    message = ensure_owner(db, {"OWNER_EMAIL": "e@example.com",
                                "OWNER_PASSWORD_HASH": hash_password(PASSWORD)})

    assert "already belongs" in message
    assert repo.get(OWNER_USER_ID).email == PLACEHOLDER_EMAIL


def test_ensure_owner_revokes_impersonation_sessions_too(repo, db):
    """C1: a session where account #1 is `impersonator_id` ("view as") must
    also fall at the password rotation, otherwise it survives and `POST
    /impersonation/exit` turns it into a full session on account #1."""
    ensure_owner(db, {"OWNER_EMAIL": "e@example.com",
                      "OWNER_PASSWORD_HASH": hash_password(PASSWORD)})
    victim = repo.create("victime@example.com", "Victime", PASSWORD)
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO sessions"
            " (token_hash, user_id, impersonator_id, created_at, expires_at)"
            " VALUES ('imp', ?, ?, 'x', 'y')", (victim.id, OWNER_USER_ID))

    ensure_owner(db, {"OWNER_EMAIL": "e@example.com",
                      "OWNER_PASSWORD_HASH": hash_password("un autre mot de passe")})

    with db._conn() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE impersonator_id = ?",
            (OWNER_USER_ID,)).fetchone()[0] == 0


def test_ensure_owner_refuses_something_that_is_not_argon2(repo, db):
    """A `$` eaten by docker compose gives a truncated string: better keep the
    old hash than lock the owner out."""
    message = ensure_owner(db, {"OWNER_EMAIL": "e@example.com",
                                "OWNER_PASSWORD_HASH": "argon2id=19"})

    assert repo.get(OWNER_USER_ID).email == PLACEHOLDER_EMAIL
    assert "argon2id" in message


def test_a_new_owner_password_ends_his_sessions(repo, db):
    ensure_owner(db, {"OWNER_EMAIL": "e@example.com",
                      "OWNER_PASSWORD_HASH": hash_password(PASSWORD)})
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, expires_at)"
            " VALUES ('h', 1, 'x', 'y')")

    ensure_owner(db, {"OWNER_EMAIL": "e@example.com",
                      "OWNER_PASSWORD_HASH": hash_password("un autre mot de passe")})

    with db._conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
