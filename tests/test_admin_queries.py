# tests/test_admin_queries.py
"""The admin page's reads, and their tolerance of batches not yet shipped."""
import json

import pytest

from src import admin_queries, llm_usage
from src.database import Database
from src.opportunities import OpportunityWorkspace
from src.users import UserRepository
from tests.user_fixtures import make_user
from tests.conftest import make_job

# The spec's schema. `IF NOT EXISTS`: if batch 6 (or 3) is already shipped, its
# table is there, with the same mandatory columns.
MAIL_ACCOUNTS = """
    CREATE TABLE IF NOT EXISTS mail_accounts (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        provider TEXT NOT NULL DEFAULT 'gmail',
        address TEXT,
        refresh_token_enc TEXT NOT NULL,
        senders TEXT,
        connected_at TEXT NOT NULL,
        last_error TEXT
    )
"""
USER_PREFERENCES = """
    CREATE TABLE IF NOT EXISTS user_preferences (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        data TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
"""


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "queries.db"))


def _link_mail(db, user_id):
    with db._conn() as conn:
        conn.execute(MAIL_ACCOUNTS)
        conn.execute(
            "INSERT INTO mail_accounts (user_id, refresh_token_enc, connected_at)"
            " VALUES (?, 'chiffre', '2026-09-21T08:00:00+00:00')", (user_id,))


def _drop(db, table):
    with db._conn() as conn:
        conn.execute(f"DROP TABLE IF EXISTS {table}")


def _row(db, user):
    [row] = admin_queries.account_rows(db, [user])
    return row


def test_a_row_says_what_the_admin_needs(db):
    users = UserRepository(db)
    user = make_user(db, "membre@exemple.fr", "Membre")
    users.set_chat_id(user.id, "777")
    llm_usage.record(db, user_id=user.id, purpose="letter",
                     input_tokens=10, output_tokens=10, cost_eur=0.4)

    row = _row(db, users.get(user.id))

    assert row["email"] == "membre@exemple.fr"
    assert row["display_name"] == "Membre"
    assert row["is_active"] is True
    assert row["is_admin"] is False
    assert row["telegram_linked"] is True
    assert row["last_login_at"] is None
    assert row["month_cost_eur"] == pytest.approx(0.4)
    assert row["budget_eur_month"] == pytest.approx(2.0)
    assert row["budget_remaining_eur"] == pytest.approx(1.6)


def test_mail_is_linked_when_the_user_has_a_mail_account(db):
    user = make_user(db, "membre@exemple.fr", "Membre")
    _link_mail(db, user.id)

    assert _row(db, user)["mail_linked"] is True


def test_mail_is_unlinked_while_the_mail_batch_is_not_delivered(db):
    user = make_user(db, "membre@exemple.fr", "Membre")
    _drop(db, "mail_accounts")

    assert _row(db, user)["mail_linked"] is False


def test_preferences_are_none_while_the_form_batch_is_not_delivered(db):
    user = make_user(db, "membre@exemple.fr", "Membre")
    _drop(db, "user_preferences")

    detail = admin_queries.user_detail(db, user)

    assert detail["preferences"] is None
    assert detail["preferences_updated_at"] is None


def test_preferences_are_given_raw(db):
    user = make_user(db, "membre@exemple.fr", "Membre")
    with db._conn() as conn:
        conn.execute(USER_PREFERENCES)
        conn.execute(
            "INSERT OR REPLACE INTO user_preferences (user_id, data, updated_at)"
            " VALUES (?, ?, '2026-09-21T09:00:00+00:00')",
            (user.id, json.dumps({"contracts": ["freelance"], "tjm_min": 500})))

    detail = admin_queries.user_detail(db, user)

    assert detail["preferences"] == {"contracts": ["freelance"], "tjm_min": 500}
    assert detail["preferences_updated_at"] == "2026-09-21T09:00:00+00:00"


def test_the_detail_gives_ratings_applications_and_opportunities(db):
    user = make_user(db, "membre@exemple.fr", "Membre")
    job = make_job(company="Deezer", title="Data Engineer")
    db.save(job, filter_reason=None)
    db.record_rating(job.id, 2, reasons=["loin"], comment="trop loin",
                     user_id=user.id)
    db.record_application(job.id, "data/letters/deezer.md", user_id=user.id)
    OpportunityWorkspace(db)          # creates the address book tables if needed
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO opportunity_events (kind, target_id, stage, channel,"
            " note, occurred_on, created_at, user_id) VALUES ('job', ?,"
            " 'contact', 'email', 'premier contact', '2026-09-20',"
            " '2026-09-20T10:00:00+00:00', ?)", (job.id, user.id))

    detail = admin_queries.user_detail(db, user)

    [rating] = detail["feedback"]
    assert (rating["job_id"], rating["rating"], rating["company"]) == (
        job.id, 2, "Deezer")
    assert rating["reasons"] == ["loin"]
    assert rating["comment"] == "trop loin"
    [application] = detail["applications"]
    assert (application["job_id"], application["title"]) == (
        job.id, "Data Engineer")
    [event] = detail["opportunities"]["events"]
    assert event["note"] == "premier contact"
    assert detail["opportunities"]["notes"] == []
    assert detail["account"]["email"] == "membre@exemple.fr"


def test_the_detail_of_one_user_never_shows_another_s(db):
    """Batch 1's isolation, seen from the admin: viewing B must show nothing of
    A."""
    alice = make_user(db, "alice@exemple.fr", "Alice")
    bob = make_user(db, "bob@exemple.fr", "Bob")
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_rating(job.id, 5, user_id=alice.id)
    db.record_application(job.id, "data/letters/a.md", user_id=alice.id)

    detail = admin_queries.user_detail(db, bob)

    assert detail["feedback"] == []
    assert detail["applications"] == []


def test_missing_opportunity_tables_give_empty_lists(db):
    user = make_user(db, "membre@exemple.fr", "Membre")
    _drop(db, "opportunity_notes")
    _drop(db, "opportunity_events")

    assert admin_queries.user_detail(db, user)["opportunities"] == {
        "notes": [], "events": []}
