"""The collection cycle, flag down then up.

Flag down, the cycle must remain STRICTLY what it was: that is the condition
for shipping this batch before the fidelity measure.
"""

import pytest
from aiohttp import web

from src import llm_usage, personal_scoring
from src.database import Database
from src.desk.preferences_api import PREFERENCES_SAVED
from src.llm import Annotation, Refinement, Usage
from src.main import register_scoring_hooks, run_collect_cycle
from src.pause import set_paused
from src.personal_scoring import UserScores
from src.scorer import apply_score
from src.telegram_notify import CycleChannel, send_personal_alerts
from src.users import UserRepository
from tests.conftest import make_job
from tests.scoring_fixtures import (make_config, make_finance, make_search,
                                    make_sp, saved_owner, saved_user)
from tests.telegram_fixtures import RecordingNotifier
from tests.test_cycle import StubNotifier, StubSource, high_score


class SpyLLM:
    """Answers on both paths and records which one was taken."""

    def __init__(self, annotation=True):
        self.scored, self.annotated, self.refined = [], [], []
        self._annotation = annotation

    async def score_job(self, job, liked, disliked):
        self.scored.append(job.id)
        return high_score()

    async def annotate_job(self, job):
        self.annotated.append(job.id)
        if not self._annotation:
            return None, Usage(500, 0, 0.0005)
        return Annotation(summary="Pipelines.", language_required="en",
                          role_family="data_eng", technologies=["Python", "dbt"],
                          sectors=["musique"]), Usage(1000, 200, 0.001)

    async def refine_job(self, job, *, profile_text, liked, disliked, language=None):
        self.refined.append(job.id)
        return Refinement(growth=90, stack=90, passion=90), Usage(2000, 100, 0.002)


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "cycle.db"))


def _count(db, table):
    with db._conn() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def _usage(db):
    with db._conn() as conn:
        return sorted((r[0] is None, r[1]) for r in conn.execute(
            "SELECT user_id, purpose FROM llm_usage"))


async def test_flag_down_the_cycle_is_exactly_the_old_one(db):
    search = make_search(alert_threshold=80)
    finance = make_finance()
    llm, notifier = SpyLLM(), StubNotifier()

    await run_collect_cycle([StubSource("s", [make_job()])], db, notifier, llm,
                            search, finance, {}, paused=False)

    expected = make_job()
    apply_score(expected, high_score(), finance, search.weights, {},
                search.seniority_penalty, search.tier_bonus,
                search.mission_terms, search.work_mode_penalty,
                prefs=search.preferences)
    stored = db.get_by_id(expected.id)
    assert llm.annotated == [] and llm.refined == []
    assert llm.scored == [expected.id]
    assert stored.score == expected.score
    assert (stored.score_growth, stored.score_stack, stored.score_passion) == (95, 95, 95)
    assert stored.sectors is None and stored.technologies is None and stored.esn is None
    assert len(notifier.alerts) == 1
    assert _count(db, "user_job_scores") == 0
    assert _count(db, "llm_usage") == 0


@pytest.fixture
def multi(db, monkeypatch):
    saved_owner(db)
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: make_sp(alert_threshold=60,
                                                  refine_threshold=0))
    return make_search(multi_user_scoring=True)


async def test_flag_up_annotates_instead_of_scoring(db, multi):
    llm, notifier = SpyLLM(), StubNotifier()
    job = make_job()

    await run_collect_cycle([StubSource("s", [job])], db, notifier, llm,
                            multi, make_finance(), {}, paused=False)

    assert llm.scored == []
    assert llm.annotated == [job.id]
    stored = db.get_by_id(job.id)
    assert stored.role_family == "data_eng"
    assert stored.technologies == ["Python", "dbt"]


async def test_flag_up_scores_every_active_user_and_mirrors_the_owner(db, multi):
    other = saved_user(db, "b@example.com")
    llm = SpyLLM()
    job = make_job()

    await run_collect_cycle([StubSource("s", [job])], db, StubNotifier(), llm,
                            multi, make_finance(), {}, paused=False)

    scores = UserScores(db)
    assert scores.rows(1)[job.id]["score"] == 90
    assert scores.rows(other.id)[job.id]["score"] == 90
    # The mirror: the owner's digest and /top still read jobs.score.
    assert db.get_by_id(job.id).score == 90
    # The annotation is shared between the two accounts that want the job
    # (batch 3 of open preferences), nothing goes to the common pot any more.
    assert _usage(db) == [(False, "annotate"), (False, "annotate"),
                          (False, "refine"), (False, "refine")]


async def test_flag_up_the_cycle_leaves_the_alert_to_send_personal_alerts(db, multi):
    """The cycle itself alerts nobody: it would go through CycleChannel,
    which is silent once scores are personal."""
    notifier = StubNotifier()
    job = make_job()

    await run_collect_cycle([StubSource("s", [job])], db, notifier, SpyLLM(),
                            multi, make_finance(), {}, paused=False)

    assert notifier.alerts == []
    assert UserScores(db).rows(1)[job.id]["notified_at"] is None


async def _cycle_then_alerts(db, multi, job, *, paused=False):
    """What production runs every six hours: the cycle through the REAL
    CycleChannel, then the personal alerts on the bare notifier."""
    users = UserRepository(db)
    users.set_chat_id(1, "42")
    notifier = RecordingNotifier()
    channel = CycleChannel(notifier, db, users, multi_user=True)
    await run_collect_cycle([StubSource("s", [job])], db, channel, SpyLLM(),
                            multi, make_finance(), {}, paused=paused)
    if paused:
        set_paused(db, 1, True)
    await send_personal_alerts(db, notifier, users, UserScores(db))
    return notifier


async def test_flag_up_the_owner_gets_their_alert_through_the_real_channel(db, multi):
    """Regression: the owner's best offers were marked notified by the
    cycle without being sent, then skipped by the alerts and the digest."""
    job = make_job()

    notifier = await _cycle_then_alerts(db, multi, job)

    alerts = [(chat, payload.id) for chat, kind, payload in notifier.sent
              if kind == "alert"]
    assert alerts == [("42", job.id)]
    assert UserScores(db).rows(1)[job.id]["notified_at"] is not None


async def test_flag_up_paused_sends_nothing(db, multi):
    job = make_job()

    notifier = await _cycle_then_alerts(db, multi, job, paused=True)

    assert notifier.chats("alert") == []
    assert UserScores(db).rows(1)[job.id]["notified_at"] is None


async def test_an_esn_posting_enters_only_when_someone_tolerates_it(db, multi,
                                                                    monkeypatch):
    """The three cases of amendment no. 2, point 15, on the real cycle."""
    tolerant = saved_user(db, "b@example.com")
    per_account = {1: make_sp(alert_threshold=60, refine_threshold=0,
                             esn_ok_cdi=False),
                  tolerant.id: make_sp(alert_threshold=60, refine_threshold=0,
                                       esn_ok_cdi=True)}
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: per_account[uid])
    job = make_job(description="Mission chez l'un de nos clients. Python, dbt.")

    # Nobody tolerates them: rejected at the pre-LLM gate, with #1's reason.
    per_account[tolerant.id] = make_sp(alert_threshold=60, refine_threshold=0,
                                      esn_ok_cdi=False)
    await run_collect_cycle([StubSource("s", [job])], db, StubNotifier(),
                            SpyLLM(), multi, make_finance(), {}, paused=False)
    assert db.get_filter_reason(job.id) == "gate:esn:permanent"
    assert UserScores(db).rows(tolerant.id) == {}

    # One account tolerates them: the job enters, excluded for #1, visible for
    # that account.
    db.forget(job.id)
    per_account[tolerant.id] = make_sp(alert_threshold=60, refine_threshold=0,
                                      esn_ok_cdi=True)
    await run_collect_cycle([StubSource("s", [job])], db, StubNotifier(),
                            SpyLLM(), multi, make_finance(), {}, paused=False)

    assert db.get_filter_reason(job.id) is None
    assert UserScores(db).rows(1)[job.id]["excluded"] == "esn:permanent"
    assert UserScores(db).rows(tolerant.id)[job.id]["excluded"] is None
    # Account #1 sees nothing more than before: the job is not on its board and
    # its mirror stays empty.
    assert db.get_by_id(job.id).score is None


async def test_flag_up_a_failed_annotation_is_retried_like_before(db, multi):
    job = make_job()

    await run_collect_cycle([StubSource("s", [job])], db, StubNotifier(),
                            SpyLLM(annotation=False), multi, make_finance(), {},
                            paused=False)

    assert db.get_filter_reason(job.id) == "llm_failed"
    # Paid for anyway, and by the account that wanted the job.
    assert _usage(db) == [(False, "annotate")]
    assert _count(db, "user_job_scores") == 0


def _annotated_job(db):
    job = make_job()
    job.role_family, job.technologies, job.sectors = "data_eng", ["Python"], []
    db.save(job, filter_reason=None)
    return job


async def test_the_form_callback_is_registered_only_with_the_flag(db):
    app = web.Application()
    app[PREFERENCES_SAVED] = []

    assert register_scoring_hooks(app, db, make_config()) is False
    assert app[PREFERENCES_SAVED] == []


async def test_saving_the_form_rescores_in_a_thread(db, monkeypatch):
    me = saved_owner(db)
    job = _annotated_job(db)
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: make_sp())
    app = web.Application()
    app[PREFERENCES_SAVED] = []

    assert register_scoring_hooks(app, db, make_config(multi_user_scoring=True))
    await app[PREFERENCES_SAVED][0](me.id, None)

    assert UserScores(db).rows(me.id)[job.id]["score"] is not None


# --- applied budget (batch 3 of open preferences) ----------------------------

def _prefs_by_user(monkeypatch, refusing=()):
    """Every account wants the job, except those in `refusing` (excluded word)."""
    monkeypatch.setattr(
        personal_scoring, "load_scoring_prefs",
        lambda base, uid: make_sp(alert_threshold=60, refine_threshold=0,
                                  title_exclude=["engineer"] if uid in refusing else []))


def _capped_owner(db):
    """Account #1 without its exemption, at the cap."""
    repo = UserRepository(db)
    repo.set_budget_exempt(1, False)
    repo.set_budget(1, 0.0)


async def test_only_those_who_want_the_posting_pay_for_its_annotation(db, monkeypatch):
    saved_owner(db)
    other = saved_user(db, "b@example.com")
    _prefs_by_user(monkeypatch, refusing={other.id})
    job = make_job()

    await run_collect_cycle([StubSource("s", [job])], db, StubNotifier(), SpyLLM(),
                            make_search(multi_user_scoring=True), make_finance(),
                            {}, paused=False)

    with db._conn() as conn:
        payers = [r[0] for r in conn.execute(
            "SELECT user_id FROM llm_usage WHERE purpose = 'annotate'")]
    assert payers == [1]


async def test_nobody_pays_for_accounts_at_their_ceiling(db, monkeypatch):
    saved_owner(db)
    _capped_owner(db)
    _prefs_by_user(monkeypatch)
    llm = SpyLLM()
    job = make_job()

    await run_collect_cycle([StubSource("s", [job])], db, StubNotifier(), llm,
                            make_search(multi_user_scoring=True), make_finance(),
                            {}, paused=False)

    assert llm.annotated == []
    assert db.get_filter_reason(job.id) == "budget"
    assert _count(db, "llm_usage") == 0


async def test_a_capped_account_leaves_the_bill_to_the_others(db, monkeypatch):
    saved_owner(db)
    _capped_owner(db)
    other = saved_user(db, "b@example.com")
    _prefs_by_user(monkeypatch)
    llm = SpyLLM()

    await run_collect_cycle([StubSource("s", [make_job()])], db, StubNotifier(),
                            llm, make_search(multi_user_scoring=True),
                            make_finance(), {}, paused=False)

    with db._conn() as conn:
        lines = sorted(tuple(r) for r in conn.execute(
            "SELECT user_id, purpose FROM llm_usage"))
    # Account #1 keeps its pre-score but is neither annotated nor refined at
    # its own expense.
    assert lines == [(other.id, "annotate"), (other.id, "refine")]
    assert llm.refined and UserScores(db).rows(1)


async def test_a_posting_held_by_the_budget_is_annotated_after_a_credit(db, monkeypatch):
    saved_owner(db)
    _capped_owner(db)
    _prefs_by_user(monkeypatch)
    llm = SpyLLM()
    job = make_job()
    cycle = lambda: run_collect_cycle(
        [StubSource("s", [make_job()])], db, StubNotifier(), llm,
        make_search(multi_user_scoring=True), make_finance(), {}, paused=False)

    await cycle()
    llm_usage.add_credit(db, 1, 1.0, created_by=None)
    await cycle()

    assert llm.annotated == [job.id]
    assert db.get_filter_reason(job.id) is None


async def test_the_global_cap_also_stops_the_historical_path(db):
    llm_usage.set_global_cap(db, 0.0)
    llm = SpyLLM()
    job = make_job()

    await run_collect_cycle([StubSource("s", [job])], db, StubNotifier(), llm,
                            make_search(), make_finance(), {}, paused=False)

    assert llm.scored == []
    assert db.get_filter_reason(job.id) == "budget"


async def test_a_gate_refusal_is_reopened_after_the_preferences_change(db, monkeypatch):
    """The refused job is judged again by the cycle that follows the change,
    and annotated if someone now wants it."""
    saved_owner(db)
    wanted = {"value": False}
    monkeypatch.setattr(
        personal_scoring, "load_scoring_prefs",
        lambda base, uid: make_sp(alert_threshold=60, refine_threshold=0,
                                  title_exclude=[] if wanted["value"]
                                  else ["engineer"]))
    job = make_job()
    search = make_search(multi_user_scoring=True)

    async def cycle():
        await run_collect_cycle([StubSource("s", [job])], db, StubNotifier(),
                                SpyLLM(), search, make_finance(), {},
                                paused=False)

    await cycle()
    assert db.get_filter_reason(job.id).startswith("gate:")

    wanted["value"] = True
    from src import user_prefs
    user_prefs.save(db, 1, user_prefs.UserPreferences())
    await cycle()

    assert db.get_filter_reason(job.id) is None
    assert job.id in UserScores(db).rows(1)
