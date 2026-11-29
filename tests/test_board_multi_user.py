"""/board/api/jobs: the current user's score when the flag is up.

aiohttp's TestClient/TestServer, not pytest-aiohttp. `app_as` (batch 1) mounts
an application where every request is a given user's.
"""
import pytest
from aiohttp.test_utils import TestClient, TestServer

from src.database import Database
from src.desk.api import add_routes
from src.personal_scoring import UserScores
from tests.conftest import make_job
from tests.scoring_fixtures import make_user
from tests.user_fixtures import app_as


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "board.db"))


@pytest.fixture
def stock(db):
    a, b = make_user(db, "a@example.com"), make_user(db, "b@example.com")
    one = make_job(url="https://example.com/une", title="Une")
    one.score = 10
    two = make_job(url="https://example.com/deux", title="Deux")
    two.score = 20
    for job in (one, two):
        db.save(job, filter_reason=None)
    scores = UserScores(db)
    scores.upsert(a.id, one.id, excluded=None, prescore=80, score=80,
                  axes={"growth": 81}, refined_at=None)
    scores.upsert(a.id, two.id, excluded=None, prescore=40, score=40,
                  axes={}, refined_at=None)
    scores.upsert(b.id, one.id, excluded="famille:data_eng", prescore=None,
                  score=None, axes=None, refined_at=None)
    scores.upsert(b.id, two.id, excluded=None, prescore=70, score=70,
                  axes={}, refined_at=None)
    db.record_rating(two.id, 4, user_id=b.id)
    return a, b


async def _get(db, user, *, flag):
    app = app_as(db, user.id)
    add_routes(app, db, multi_user_scoring=flag)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/board/api/jobs")
        assert resp.status == 200
        return (await resp.json())["jobs"]


async def test_each_user_sees_their_own_order_and_scores(db, stock):
    a, b = stock

    rows_a = await _get(db, a, flag=True)
    rows_b = await _get(db, b, flag=True)

    assert [(l["title"], l["score"]) for l in rows_a] == [("Une", 80), ("Deux", 40)]
    assert rows_a[0]["score_growth"] == 81
    # What B excluded does not appear on its board.
    assert [(l["title"], l["score"]) for l in rows_b] == [("Deux", 70)]


async def test_verdicts_stay_personal(db, stock):
    a, b = stock

    assert (await _get(db, b, flag=True))[0]["rating"] == 4
    two_seen_by_a = [l for l in await _get(db, a, flag=True) if l["title"] == "Deux"]
    assert two_seen_by_a[0]["rating"] is None


async def test_flag_down_the_board_keeps_jobs_score(db, stock):
    a, _ = stock

    rows = await _get(db, a, flag=False)

    assert [(l["title"], l["score"]) for l in rows] == [("Deux", 20), ("Une", 10)]
