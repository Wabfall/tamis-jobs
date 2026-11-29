"""The switch to per-account scoring needs nothing typed by hand.

Raising `multi_user_scoring` alone used to leave every board empty (no
`user_job_scores` yet) and the owner-only rejections frozen; a saved
expectation never reached the offers the gate had refused. These tests pin
what now happens on its own.
"""
import pytest
from aiohttp.test_utils import TestClient, TestServer

from src import main, personal_scoring
from src.backfill import (SWITCH_STATE_KEY, catch_up_multi_user,
                          release_owner_rejections)
from src.database import Database
from src.desk.api import add_routes
from src.personal_scoring import UserScores, ensure_scored
from tests.conftest import make_job
from tests.scoring_fixtures import (make_config, make_finance, make_search,
                                    make_sp, make_user, saved_owner,
                                    saved_user)
from tests.test_cycle_multi_user import SpyLLM
from tests.user_fixtures import app_as


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "switch.db"))


@pytest.fixture
def any_prefs(monkeypatch):
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: make_sp(refine_threshold=0))


def _save(db, slug, reason, **facts):
    job = make_job(url=f"https://example.com/{slug}", title=slug)
    for name, value in facts.items():
        setattr(job, name, value)
    db.save(job, filter_reason=reason)
    return job


def test_owner_rejections_are_released_once(db):
    pm = _save(db, "pm", "title:out_of_scope")
    gated = _save(db, "gated", "gate:metier")
    failed = _save(db, "failed", "llm_failed")

    assert release_owner_rejections(db) == 2
    assert not db.exists(pm.id) and not db.exists(gated.id)
    # A failure is already retried on its own: its trace is kept.
    assert db.exists(failed.id)
    assert db.get_state(SWITCH_STATE_KEY)

    # Once: a restart must not forget what the per-account gate refused since.
    _save(db, "later", "gate:metier")
    assert release_owner_rejections(db) == 0


async def test_catch_up_rates_every_served_account_on_the_stock(db, any_prefs):
    me, other = saved_owner(db), saved_user(db, "leo@example.com")
    newcomer = make_user(db, "new@example.com")
    job = _save(db, "kept", None)
    _save(db, "pm", "title:out_of_scope")

    counts = await catch_up_multi_user(
        db, SpyLLM(), make_finance(), make_search(multi_user_scoring=True),
        [me, other, newcomer])

    assert counts["released"] == 1
    assert job.id in UserScores(db).rows(me.id)
    assert job.id in UserScores(db).rows(other.id)
    assert [j.id for j, _, _ in UserScores(db).board(other.id)] == [job.id]
    # Never saved its preferences: not served (its board visit rates it).
    assert UserScores(db).rows(newcomer.id) == {}


def test_ensure_scored_rates_a_new_account_once(db, any_prefs):
    leo = make_user(db, "leo@example.com")
    _save(db, "kept", None)

    assert ensure_scored(db, leo.id, make_finance()) == 1
    assert ensure_scored(db, leo.id, make_finance()) == 0


async def test_a_new_account_sees_a_rated_board_at_its_first_visit(db, any_prefs):
    leo = make_user(db, "leo@example.com")
    job = _save(db, "kept", None)
    app = app_as(db, leo.id)
    add_routes(app, db, finance=make_finance(), multi_user_scoring=True)

    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/board/api/jobs")
        rows = (await resp.json())["jobs"]

    assert [r["id"] for r in rows] == [job.id]


async def test_startup_catches_up_before_the_first_cycle(db, monkeypatch):
    calls = []

    async def catch_up(*args, **kwargs):
        calls.append("catch_up")

    async def collect():
        calls.append("collect")

    monkeypatch.setattr(main, "catch_up_multi_user", catch_up)

    await main.run_startup(db, None, make_config(multi_user_scoring=True),
                           collect)
    assert calls == ["catch_up", "collect"]

    calls.clear()
    await main.run_startup(db, None, make_config(multi_user_scoring=False),
                           collect)
    assert calls == ["collect"]


async def test_a_failed_catch_up_does_not_stop_collection(db, monkeypatch):
    collected = []

    async def broken(*args, **kwargs):
        raise RuntimeError("model down")

    async def collect():
        collected.append(True)

    monkeypatch.setattr(main, "catch_up_multi_user", broken)

    await main.run_startup(db, None, make_config(multi_user_scoring=True),
                           collect)
    assert collected == [True]
