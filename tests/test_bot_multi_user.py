"""/rescore, flag up: everyone's stage 2, without calling the model."""
import pytest

from src import personal_scoring
from src.bot import JobBot
from src.database import Database
from src.personal_scoring import UserScores
from src.users import UserRepository
from tests.conftest import make_job
from tests.scoring_fixtures import (make_finance, make_search, make_sp,
                                    saved_owner, saved_user)
from tests.test_bot import FakeLLM, FakeNotifier, FakeUpdate


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "bot.db"))


@pytest.fixture
def users(db):
    return UserRepository(db)


def _bot(db, users, tmp_path, *, flag):
    return JobBot(db=db, notifier=FakeNotifier(), llm=FakeLLM(), users=users,
                  letters_dir=str(tmp_path / "letters"), digest_size=5,
                  finance=make_finance(),
                  search=make_search(multi_user_scoring=flag))


async def test_rescore_replays_stage_two_for_every_active_user(db, users, tmp_path,
                                                                monkeypatch):
    me = saved_owner(db)
    users.set_chat_id(me.id, "42")
    other = saved_user(db, "b@example.com")
    job = make_job()
    job.role_family, job.technologies, job.sectors = "data_eng", ["Python"], []
    db.save(job, filter_reason=None)
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: make_sp())
    bot = _bot(db, users, tmp_path, flag=True)

    await bot.cmd_rescore(FakeUpdate(), None)

    assert job.id in UserScores(db).rows(me.id)
    assert job.id in UserScores(db).rows(other.id)
    assert db.get_by_id(job.id).score is not None
    assert "multi-utilisateur" in bot._notifier.texts[0]
    assert bot._llm.calls == []
