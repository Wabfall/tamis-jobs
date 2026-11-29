# tests/test_llm_usage.py
"""The LLM usage counter: what batch 4 will read to cap spending."""
from datetime import datetime, timezone

import pytest

from src import llm_usage
from src.database import Database
from src.users import UserRepository
from tests.user_fixtures import make_user

SEP_15 = datetime(2026, 9, 15, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "usage.db"))


def _insert(db, user_id, at, cost):
    """A dated row: `record` always dates from now."""
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO llm_usage (user_id, at, purpose, input_tokens,"
            " output_tokens, cost_eur) VALUES (?, ?, 'refine', 1, 1, ?)",
            (user_id, at, cost))


def test_a_recorded_call_counts_in_the_month(db):
    user = make_user(db, "a@exemple.fr", "A")

    llm_usage.record(db, user_id=user.id, purpose="letter",
                     input_tokens=1200, output_tokens=3000, cost_eur=0.0089)

    assert llm_usage.month_cost(db, user.id) == pytest.approx(0.0089)


def test_the_row_keeps_its_tokens_and_purpose(db):
    llm_usage.record(db, user_id=None, purpose="annotate",
                     input_tokens=900, output_tokens=150, cost_eur=0.0001)

    with db._conn() as conn:
        row = conn.execute(
            "SELECT user_id, purpose, input_tokens, output_tokens, at"
            " FROM llm_usage").fetchone()
    assert (row["user_id"], row["purpose"], row["input_tokens"],
            row["output_tokens"]) == (None, "annotate", 900, 150)
    assert row["at"].endswith("+00:00")     # UTC, comparable en texte


def test_an_unknown_purpose_is_refused(db):
    """Closed list, like the board's reasons: a typo would make a ghost
    category in the per-usage sums."""
    with pytest.raises(ValueError, match="scoring"):
        llm_usage.record(db, user_id=None, purpose="scoring",
                         input_tokens=1, output_tokens=1, cost_eur=0.0)


def test_the_month_is_the_calendar_month_in_utc(db):
    user = make_user(db, "a@exemple.fr", "A")
    _insert(db, user.id, "2026-08-31T23:59:59+00:00", 1.0)   # mois precedent
    _insert(db, user.id, "2026-09-01T00:00:00+00:00", 0.25)  # premiere seconde
    _insert(db, user.id, "2026-09-30T23:59:59+00:00", 0.50)  # derniere seconde
    _insert(db, user.id, "2026-10-01T00:00:00+00:00", 2.0)   # mois suivant

    assert llm_usage.month_cost(db, user.id, now=SEP_15) == pytest.approx(0.75)


def test_december_rolls_over_to_january(db):
    user = make_user(db, "a@exemple.fr", "A")
    _insert(db, user.id, "2026-12-31T23:00:00+00:00", 0.40)
    _insert(db, user.id, "2027-01-01T00:00:00+00:00", 9.0)

    december = datetime(2026, 12, 10, tzinfo=timezone.utc)
    assert llm_usage.month_cost(db, user.id, now=december) == pytest.approx(0.40)


def test_none_sums_only_the_shared_lines(db):
    user = make_user(db, "a@exemple.fr", "A")
    _insert(db, None, "2026-09-10T00:00:00+00:00", 0.05)
    _insert(db, user.id, "2026-09-10T00:00:00+00:00", 0.30)

    assert llm_usage.month_cost(db, None, now=SEP_15) == pytest.approx(0.05)
    assert llm_usage.month_cost(db, user.id, now=SEP_15) == pytest.approx(0.30)


def test_an_empty_month_costs_zero_not_none(db):
    assert llm_usage.month_cost(db, None, now=SEP_15) == 0.0


def test_the_remaining_budget_is_the_budget_minus_the_month(db):
    users = UserRepository(db)
    user = make_user(db, "a@exemple.fr", "A")
    users.set_budget(user.id, 3.0)
    _insert(db, user.id, "2026-09-10T00:00:00+00:00", 1.25)

    remaining = llm_usage.budget_remaining(db, users.get(user.id), now=SEP_15)

    assert remaining == pytest.approx(1.75)


def test_an_overrun_shows_as_negative(db):
    """No floor at zero: an overrun must show on the admin page, and "<= 0"
    stays batch 4's stop test."""
    users = UserRepository(db)
    user = make_user(db, "a@exemple.fr", "A")
    users.set_budget(user.id, 1.0)
    _insert(db, user.id, "2026-09-10T00:00:00+00:00", 1.5)

    assert llm_usage.budget_remaining(
        db, users.get(user.id), now=SEP_15) == pytest.approx(-0.5)
