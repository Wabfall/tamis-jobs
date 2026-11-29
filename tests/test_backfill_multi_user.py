"""The backfill: stage 1 on the stock, stage 2 for everyone, stage 3 under
budget."""
import pytest

from src import personal_scoring
from src.backfill import backfill_multi_user, postings_to_annotate_neutrally
from src.database import Database
from src.personal_scoring import UserScores
from tests.conftest import make_job
from tests.scoring_fixtures import (make_finance, make_search, make_sp,
                                    saved_owner, saved_user)
from tests.test_cycle_multi_user import SpyLLM


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "backfill.db"))


def _stock(db):
    fresh_one = make_job(url="https://example.com/neuve")
    fresh_one.score = 55
    db.save(fresh_one, filter_reason=None)
    done = make_job(url="https://example.com/faite")
    done.technologies, done.sectors, done.role_family = [], [], "data_eng"
    db.save(done, filter_reason=None)
    rejected = make_job(url="https://example.com/rejetee")
    db.save(rejected, filter_reason="title:out_of_scope")
    return fresh_one, done


def test_only_postings_never_annotated_are_selected(db):
    fresh_one, _ = _stock(db)

    assert [j.id for j in postings_to_annotate_neutrally(db)] == [fresh_one.id]


async def test_the_three_stages_run_and_can_be_resumed(db, monkeypatch):
    me = saved_owner(db)
    other = saved_user(db, "b@example.com")
    fresh_one, done = _stock(db)
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: make_sp(refine_threshold=0))
    llm = SpyLLM()

    account = await backfill_multi_user(db, llm, make_finance(), make_search(),
                                       [me, other])

    assert account["annotated"] == 1 and account["failed"] == 0
    assert llm.annotated == [fresh_one.id]
    assert account["rescored"] == 4
    # Only the exempt owner is refined; the other account gets stage 2 alone.
    assert account["refined"] == 2
    assert db.get_by_id(fresh_one.id).technologies == ["Python", "dbt"]
    # Flag down: the mirror is not written, jobs.score stays the old one.
    assert db.get_by_id(fresh_one.id).score == 55
    # The stock is born notified: no avalanche of alerts at batch 5.
    assert UserScores(db).rows(other.id)[fresh_one.id]["notified_at"] is not None

    llm_bis = SpyLLM()
    await backfill_multi_user(db, llm_bis, make_finance(), make_search(),
                              [me, other])
    assert llm_bis.annotated == [] and llm_bis.refined == []


async def test_the_mirror_is_written_once_the_flag_is_up(db, monkeypatch):
    me = saved_owner(db)
    fresh_one, _ = _stock(db)
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: make_sp(refine_threshold=0))

    await backfill_multi_user(db, SpyLLM(), make_finance(),
                              make_search(multi_user_scoring=True), [me])

    assert db.get_by_id(fresh_one.id).score == 90


async def test_only_an_exempt_account_is_refined_by_the_backfill(db, monkeypatch):
    """A capped account leaves the plan's drivers: refining a newcomer's whole
    stock at onboarding would stop their collection for the month."""
    me = saved_owner(db)
    other = saved_user(db, "b@example.com")
    assert me.budget_exempt and not other.budget_exempt
    fresh_one, done = _stock(db)
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: make_sp(refine_threshold=0))

    account = await backfill_multi_user(db, SpyLLM(), make_finance(),
                                        make_search(), [me, other])

    assert account["refined"] == 2
    for job in (fresh_one, done):
        assert UserScores(db).rows(me.id)[job.id]["refined"] is True
        row = UserScores(db).rows(other.id)[job.id]
        assert row["refined"] is False and row["score"] is not None
    with db._conn() as conn:
        charged = conn.execute("SELECT COUNT(*) FROM llm_usage WHERE "
                               "purpose = 'refine' AND user_id = ?",
                               (other.id,)).fetchone()[0]
    assert charged == 0
