# tests/test_budget.py
"""The applied budget (batch 3 of open preferences): monthly cap, exemption,
global cap, annotation sharing, warnings."""
from datetime import datetime, timezone

import pytest

from src import budget, llm_usage
from src.i18n import localise
from src.database import Database
from src.llm import Usage
from src.pause import set_paused
from src.telegram_notify import CycleChannel
from src.users import OWNER_USER_ID, UserRepository
from tests.telegram_fixtures import RecordingNotifier, member
from tests.user_fixtures import make_user

OCT_10 = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
NOV_02 = datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "budget.db"))


@pytest.fixture
def users(db):
    return UserRepository(db)


def _spend(db, user_id, cost, at="2026-10-05T10:00:00+00:00", purpose="refine"):
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO llm_usage (user_id, at, purpose, input_tokens,"
            " output_tokens, cost_eur) VALUES (?, ?, ?, 1, 1, ?)",
            (user_id, at, purpose, cost))


# --- storage -----------------------------------------------------------------

def test_account_number_one_is_born_exempt_and_the_others_are_not(db, users):
    other = make_user(db, "a@exemple.fr", "A")

    assert users.get(OWNER_USER_ID).budget_exempt is True
    assert other.budget_exempt is False


def test_exemption_can_be_toggled(db, users):
    other = make_user(db, "a@exemple.fr", "A")

    users.set_budget_exempt(other.id, True)

    assert users.get(other.id).budget_exempt is True


def test_a_new_account_takes_the_default_budget_of_the_moment(db):
    assert make_user(db, "a@exemple.fr", "A").llm_budget_eur_month == 2.0

    llm_usage.set_default_budget(db, 3.5)

    assert make_user(db, "b@exemple.fr", "B").llm_budget_eur_month == 3.5


def test_the_global_cap_defaults_to_a_safety_net_and_can_be_lifted(db):
    assert llm_usage.global_cap(db) == llm_usage.DEFAULT_GLOBAL_CAP_EUR

    llm_usage.set_global_cap(db, None)
    assert llm_usage.global_cap(db) is None

    llm_usage.set_global_cap(db, 7)
    assert llm_usage.global_cap(db) == 7.0


def test_a_credit_counts_for_its_month_only(db):
    user = make_user(db, "a@exemple.fr", "A")

    llm_usage.add_credit(db, user.id, 1.5, created_by=None, now=OCT_10)

    assert llm_usage.month_budget(db, user, now=OCT_10) == pytest.approx(3.5)
    assert llm_usage.month_budget(db, user, now=NOV_02) == pytest.approx(2.0)


def test_credits_leave_with_their_account(db, users):
    user = make_user(db, "a@exemple.fr", "A")
    llm_usage.add_credit(db, user.id, 1.0, created_by=None)

    users.delete(user.id)

    with db._conn() as conn:
        assert conn.execute("SELECT count(*) FROM budget_credits").fetchone()[0] == 0


def test_by_purpose_names_every_stage_even_at_zero(db):
    user = make_user(db, "a@exemple.fr", "A")
    _spend(db, user.id, 0.25, purpose="annotate")
    _spend(db, user.id, 0.5, purpose="refine")

    parts = llm_usage.by_purpose(db, user.id, now=OCT_10)

    assert parts == {"annotate": 0.25, "refine": 0.5, "letter": 0.0, "mail": 0.0,
                     "prospect": 0.0, "cv": 0.0}


def test_recent_months_cross_the_new_year():
    months = llm_usage.recent_months(datetime(2027, 2, 3, tzinfo=timezone.utc))

    assert [m.strftime("%Y-%m") for m in months] == ["2027-02", "2027-01", "2026-12"]


# --- levels and the right to spend -------------------------------------------

@pytest.mark.parametrize("spent, level", [
    (0.0, "ok"), (1.59, "ok"), (1.6, "warning"), (1.99, "warning"),
    (2.0, "exhausted"), (3.0, "exhausted"),
])
def test_the_levels_are_80_and_100_percent(spent, level):
    assert budget.level_for(spent, 2.0) == level


def test_a_zero_budget_is_an_exhausted_account():
    assert budget.level_for(0.0, 0.0) == "exhausted"


def test_an_exempt_account_is_never_warned():
    assert budget.level_for(9.0, 2.0, exempt=True) == "ok"


def test_status_counts_the_credit_in_the_ceiling(db):
    user = make_user(db, "a@exemple.fr", "A")
    _spend(db, user.id, 2.1)
    llm_usage.add_credit(db, user.id, 1.0, created_by=None, now=OCT_10)

    st = budget.status(db, user, now=OCT_10)

    assert (st.budget_eur, st.level) == (pytest.approx(3.0), "ok")
    assert st.as_dict()["remaining_eur"] == pytest.approx(0.9)


def test_an_account_spends_until_its_ceiling(db, users):
    user = make_user(db, "a@exemple.fr", "A")
    _spend(db, user.id, 1.99)
    assert budget.can_spend(db, user, now=OCT_10) is True

    _spend(db, user.id, 0.01)
    assert budget.can_spend(db, user, now=OCT_10) is False


def test_a_credit_reopens_the_tap(db):
    user = make_user(db, "a@exemple.fr", "A")
    _spend(db, user.id, 2.5)

    llm_usage.add_credit(db, user.id, 1.0, created_by=None, now=OCT_10)

    assert budget.can_spend(db, user, now=OCT_10) is True


def test_the_first_of_the_month_reopens_the_tap(db):
    user = make_user(db, "a@exemple.fr", "A")
    _spend(db, user.id, 2.5)

    assert budget.can_spend(db, user, now=NOV_02) is True


def test_an_exempt_account_spends_past_its_ceiling(db, users):
    owner = users.get(OWNER_USER_ID)
    _spend(db, owner.id, 9.0)

    assert budget.can_spend(db, owner, now=OCT_10) is True


def test_the_global_cap_stops_everyone_exempt_included(db, users):
    owner = users.get(OWNER_USER_ID)
    other = make_user(db, "a@exemple.fr", "A")
    llm_usage.set_global_cap(db, 1.0)
    _spend(db, None, 1.0, purpose="annotate")

    assert budget.global_cap_reached(db, now=OCT_10) is True
    assert budget.can_spend(db, owner, now=OCT_10) is False
    assert budget.can_spend(db, other, now=OCT_10) is False


def test_without_global_cap_nothing_is_stopped_globally(db):
    llm_usage.set_global_cap(db, None)
    _spend(db, None, 500.0, purpose="annotate")

    assert budget.global_cap_reached(db, now=OCT_10) is False


# --- annotation sharing ------------------------------------------------------

def _rows(db):
    with db._conn() as conn:
        return sorted((r["user_id"] or 0, r["purpose"], r["input_tokens"],
                       round(r["cost_eur"], 6))
                      for r in conn.execute("SELECT * FROM llm_usage"))


def test_an_annotation_is_shared_equally_by_those_who_want_it(db):
    a = make_user(db, "a@exemple.fr", "A")
    b = make_user(db, "b@exemple.fr", "B")

    budget.charge_annotation(db, Usage(1000, 200, 0.003), [a, b])

    assert _rows(db) == [(a.id, "annotate", 500, 0.0015),
                         (b.id, "annotate", 500, 0.0015)]


def test_an_annotation_nobody_wants_goes_to_the_common_pot(db):
    budget.charge_annotation(db, Usage(1000, 200, 0.003), [])

    assert _rows(db) == [(0, "annotate", 1000, 0.003)]


# --- warnings ----------------------------------------------------------------

def test_warnings_go_out_once_per_threshold_and_per_month(db, users):
    user = make_user(db, "a@exemple.fr", "A")
    _spend(db, user.id, 1.7)

    [(who, text)] = budget.pending_notices(db, [user], now=OCT_10)
    assert who.id == user.id and "85 %" in text
    assert budget.pending_notices(db, [user], now=OCT_10) == []

    _spend(db, user.id, 0.4)
    [(_, text)] = budget.pending_notices(db, [user], now=OCT_10)
    assert "atteint" in text and "2,10 € sur 2,00 €" in text
    assert budget.pending_notices(db, [user], now=OCT_10) == []


def test_reaching_the_ceiling_directly_skips_the_80_percent_warning(db):
    user = make_user(db, "a@exemple.fr", "A")
    _spend(db, user.id, 2.5)

    [(_, text)] = budget.pending_notices(db, [user], now=OCT_10)

    assert "atteint" in text


def test_a_new_month_warns_again(db):
    user = make_user(db, "a@exemple.fr", "A")
    _spend(db, user.id, 1.7)
    budget.pending_notices(db, [user], now=OCT_10)
    _spend(db, user.id, 1.7, at="2026-11-01T10:00:00+00:00")

    assert len(budget.pending_notices(db, [user], now=NOV_02)) == 1


def test_exempt_and_inactive_accounts_are_not_warned(db, users):
    owner = users.get(OWNER_USER_ID)
    gone = make_user(db, "a@exemple.fr", "A")
    users.set_active(gone.id, False)
    _spend(db, owner.id, 9.0)
    _spend(db, gone.id, 9.0)

    assert budget.pending_notices(db, users.list_all(), now=OCT_10) == []


def test_the_global_notice_goes_out_once_per_month(db):
    llm_usage.set_global_cap(db, 1.0)
    _spend(db, None, 1.0, purpose="annotate")

    notice = budget.global_notice(db, now=OCT_10)
    assert "global LLM cap" in notice
    assert "Plafond LLM global" in localise("fr", notice)
    assert budget.global_notice(db, now=OCT_10) is None


async def test_the_cycle_channel_sends_the_notices_by_telegram(db, users):
    linked = member(users, "a@exemple.fr", chat_id="77")
    unlinked = member(users, "b@exemple.fr")
    paused = member(users, "c@exemple.fr", chat_id="99")
    set_paused(db, paused.id, True)
    for user in (linked, unlinked, paused):
        llm_usage.record(db, user_id=user.id, purpose="refine", input_tokens=1,
                         output_tokens=1, cost_eur=1.7)
    notifier = RecordingNotifier()

    await CycleChannel(notifier, db, users, multi_user=True).send_budget_notices()

    assert notifier.chats("text") == ["77"]
    # Recorded as sent anyway: the pages' banner takes over.
    assert budget.pending_notices(db, [unlinked, paused]) == []


async def test_the_global_notice_reaches_the_linked_admins(db, users):
    users.set_chat_id(OWNER_USER_ID, "42")
    llm_usage.set_global_cap(db, 0.5)
    llm_usage.record(db, user_id=None, purpose="annotate", input_tokens=1,
                     output_tokens=1, cost_eur=0.5)
    notifier = RecordingNotifier()

    await CycleChannel(notifier, db, users, multi_user=True).send_budget_notices()

    assert notifier.chats("text") == ["42"]
