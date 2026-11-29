"""An account is served only once it has saved its preferences.

A never-saved account has no role, so it "constrains nothing" and would want
every job: it must neither drive collection, nor pay for annotations, nor get
scores, until it saves its form. The next cycle then takes it into account.
"""
import pytest

from src import personal_scoring, search_plan, user_prefs
from src.database import Database
from src.main import run_collect_cycle
from src.users import UserRepository
from tests.conftest import make_job
from tests.scoring_fixtures import (make_finance, make_search, make_sp,
                                    make_user, mark_saved, owner)
from tests.test_cycle import StubNotifier, StubSource
from tests.test_cycle_multi_user import SpyLLM, _usage
from tests.test_search_plan import ALL, sp_with


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "served.db"))


def _count_rows(db, user_id):
    with db._conn() as conn:
        return conn.execute("SELECT COUNT(*) FROM user_job_scores "
                            "WHERE user_id = ?", (user_id,)).fetchone()[0]


# --- the helper --------------------------------------------------------------

def test_served_keeps_the_active_accounts_that_saved(db):
    me = owner(db)
    saved = make_user(db, "saved@example.com")
    never = make_user(db, "never@example.com")
    off = make_user(db, "off@example.com")
    mark_saved(db, me, saved, off)
    UserRepository(db).set_active(off.id, False)
    users = UserRepository(db)

    everyone = users.list_active()
    assert [u.id for u in everyone] == [me.id, saved.id, never.id]
    assert [u.id for u in user_prefs.served(db, everyone)] == [me.id, saved.id]
    # An inactive account is out even when handed in, whatever it saved.
    assert user_prefs.served(db, [users.get(off.id)]) == []


# --- the gate ----------------------------------------------------------------

@pytest.fixture
def two_accounts(db, monkeypatch):
    """#1 (saved) only wants Spain; the second account never saved, and with
    its empty preferences would want everything."""
    me = owner(db)
    never = make_user(db, "never@example.com")
    mark_saved(db, me)
    per_account = {me.id: make_sp(countries=["ES"]), never.id: make_sp()}
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: per_account[uid])
    return me, never


async def test_a_never_saved_account_does_not_make_a_refused_job_wanted(
        db, two_accounts):
    me, never = two_accounts
    llm = SpyLLM()
    job = make_job()   # a French job: #1 refuses it, the empty account takes it

    await run_collect_cycle([StubSource("s", [job])], db, StubNotifier(), llm,
                            make_search(multi_user_scoring=True),
                            make_finance(), {}, paused=False)

    assert db.get_filter_reason(job.id).startswith("gate:")
    assert llm.annotated == []
    assert _usage(db) == []
    assert _count_rows(db, never.id) == 0


async def test_the_first_save_serves_the_account_on_the_next_cycle(
        db, two_accounts):
    me, never = two_accounts
    llm = SpyLLM()
    job = make_job()
    search = make_search(multi_user_scoring=True)
    await run_collect_cycle([StubSource("s", [job])], db, StubNotifier(), llm,
                            search, make_finance(), {}, paused=False)
    assert db.get_filter_reason(job.id).startswith("gate:")
    marker = db.get_state(personal_scoring._GATE_MARKER_KEY)

    user_prefs.save(db, never.id, user_prefs.UserPreferences())

    await run_collect_cycle([StubSource("s", [job])], db, StubNotifier(), llm,
                            search, make_finance(), {}, paused=False)
    assert db.get_state(personal_scoring._GATE_MARKER_KEY) != marker
    assert llm.annotated == [job.id]
    assert db.get_filter_reason(job.id) is None
    # It is the one that wanted the job, so it is the one that paid.
    assert _usage(db)[0] == (False, "annotate")
    assert _count_rows(db, never.id) == 1


# --- the plan ----------------------------------------------------------------

def test_the_plan_ignores_a_never_saved_account(db, monkeypatch):
    me = owner(db)
    never = make_user(db, "never@example.com")
    mark_saved(db, me)
    per_account = {me.id: sp_with(jobs=["data_engineer"]),
                   never.id: sp_with(jobs=["product_manager"])}
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: per_account[uid])

    drivers, served = search_plan.wishes(db, multi_user=True)

    assert [w.user_id for w in drivers] == [me.id]
    assert [w.user_id for w in served] == [me.id]


def test_a_never_saved_account_still_gets_an_estimate_for_its_first_form(
        db, monkeypatch):
    me = owner(db)
    first = make_user(db, "first@example.com")
    mark_saved(db, me)
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: sp_with())

    result = search_plan.collect_preview(
        db, first, sp_with(jobs=["data_engineer"], countries=["FR"]), ALL)

    assert result["queries"] > 0
    # Alone with #1 on the same job: the queries are shared.
    assert result["shared"] > 0


# --- scoring -----------------------------------------------------------------

async def test_score_cycle_writes_nothing_for_a_never_saved_account(
        db, monkeypatch):
    me = owner(db)
    never = make_user(db, "never@example.com")
    mark_saved(db, me)
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: make_sp(refine_threshold=0))
    job = make_job()
    job.role_family = "data_eng"
    db.save(job, filter_reason=None)

    await personal_scoring.score_cycle(
        db, UserRepository(db).list_active(), [db.get_by_id(job.id)],
        SpyLLM(), make_finance())

    assert _count_rows(db, me.id) == 1
    assert _count_rows(db, never.id) == 0


async def test_backfill_leaves_a_never_saved_account_alone(db, monkeypatch):
    from src.backfill import backfill_multi_user
    me = owner(db)
    never = make_user(db, "never@example.com")
    mark_saved(db, me)
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: make_sp(refine_threshold=0))
    job = make_job()
    job.role_family = "data_eng"
    job.technologies = ["Python"]
    db.save(job, filter_reason=None)

    await backfill_multi_user(db, SpyLLM(), make_finance(), make_search(),
                              UserRepository(db).list_active())

    assert _count_rows(db, never.id) == 0


def test_tolerating_consultancies_is_read_from_served_accounts_only(
        db, monkeypatch):
    me = owner(db)
    never = make_user(db, "never@example.com")
    mark_saved(db, me)
    per_account = {me.id: make_sp(esn_ok_cdi=False),
                   never.id: make_sp(esn_ok_cdi=True)}
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: per_account[uid])

    assert personal_scoring.esn_cdi_tolerated(db) is False


# --- Telegram ----------------------------------------------------------------

async def test_a_never_saved_linked_account_gets_no_empty_digest(db):
    from tests.test_telegram_notify import FakeScores, RecordingNotifier, prefs
    me = owner(db)
    never = make_user(db, "never@example.com")
    users = UserRepository(db)
    users.set_chat_id(me.id, "42")
    users.set_chat_id(never.id, "77")
    mark_saved(db, me)
    notifier = RecordingNotifier()

    shown = await __import__("src.telegram_notify", fromlist=["x"]) \
        .send_personal_digests(db, notifier, users, FakeScores(),
                               prefs_for=lambda uid: prefs())

    assert notifier.chats("digest") == ["42"]
    assert never.id not in shown
