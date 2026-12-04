"""Sunday's recap on Telegram: opt-in, the week of one account."""

import pytest

from src import user_prefs
from src.database import Database
from src.telegram_notify import send_weekly_recaps, weekly_recap
from tests.conftest import make_job
from tests.user_fixtures import make_user


class FakeNotifier:
    def __init__(self):
        self.sent = []

    async def send_text(self, chat_id, text):
        self.sent.append((chat_id, text))


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "recap.db"))


def _linked(db, email="r@exemple.fr", recap=True):
    from src.users import UserRepository
    user = make_user(db, email)
    repo = UserRepository(db)
    repo.set_chat_id(user.id, str(4000 + user.id))
    prefs = user_prefs.validate({"weekly_recap": recap})
    user_prefs.save(db, user.id, prefs)
    return repo.get(user.id), repo


def test_the_recap_is_opt_in():
    assert user_prefs.validate({}).weekly_recap is False
    assert user_prefs.validate({"weekly_recap": True}).weekly_recap is True


def test_the_week_counts_applications_sent(db):
    user, _ = _linked(db)
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=user.id, source="web")
    week = weekly_recap(db, user)
    assert week["sent"] == 1
    assert set(week) == {"nuggets", "sent", "replies", "interviews", "reminders"}


async def test_only_those_who_asked_get_it(db):
    asked, repo = _linked(db, "a@exemple.fr", recap=True)
    _linked(db, "b@exemple.fr", recap=False)
    notifier = FakeNotifier()
    told = await send_weekly_recaps(db, notifier, repo)
    assert told == [asked.id]
    assert len(notifier.sent) == 1
