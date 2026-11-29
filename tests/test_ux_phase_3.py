"""UX phase 3: reminders at J+7 and J+14, interviews as a calendar, company
pages, weight suggestions drawn from the ratings."""
from datetime import date, datetime, timedelta, timezone

import pytest
from aiohttp.test_utils import TestClient, TestServer

from src import reminders
from src.database import Database
from src.desk.api import add_routes
from src.users import OWNER_USER_ID
from tests.conftest import make_job
from tests.user_fixtures import app_as


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "ux3.db"))


@pytest.fixture
async def board(db):
    app = app_as(db)
    add_routes(app, db)
    async with TestClient(TestServer(app)) as client:
        yield client, db


def _sent(db, job, days_ago: int):
    db.save(job, filter_reason=None)
    db.set_application_status(
        job.id, "sent", user_id=OWNER_USER_ID,
        at=datetime.now(timezone.utc) - timedelta(days=days_ago))


# --- reminders ---------------------------------------------------------------

def test_the_first_reminder_falls_a_week_after_sending(db):
    job = make_job()
    _sent(db, job, 8)

    view = reminders.reminders(db, OWNER_USER_ID, date.today())[job.id]

    assert view["step"] == 1
    assert view["late"] is True
    assert view["sent_days"] == 8


def test_following_up_plans_the_second_at_two_weeks_then_none(db):
    job = make_job()
    _sent(db, job, 7)
    today = date.today()
    sent = today - timedelta(days=7)

    first = reminders.mark_done(db, job.id, user_id=OWNER_USER_ID, today=today)
    assert first == {"follow_up_at": (sent + timedelta(days=14)).isoformat(),
                     "follow_ups_done": 1}
    assert reminders.reminders(db, OWNER_USER_ID, today)[job.id]["step"] == 2

    second = reminders.mark_done(db, job.id, user_id=OWNER_USER_ID, today=today)
    assert second == {"follow_up_at": None, "follow_ups_done": 2}
    assert job.id not in reminders.reminders(db, OWNER_USER_ID, today)


def test_a_late_first_reminder_does_not_crowd_the_second():
    """Followed up on day 12: the second is not two days later."""
    today = date(2026, 11, 20)
    sent = today - timedelta(days=12)
    assert reminders.next_after(1, sent, today) == today + timedelta(
        days=reminders.MIN_GAP_DAYS)


def test_a_new_step_starts_the_reminders_over(db):
    job = make_job()
    _sent(db, job, 9)
    reminders.mark_done(db, job.id, user_id=OWNER_USER_ID, today=date.today())

    db.set_application_status(job.id, "acknowledged", user_id=OWNER_USER_ID)

    assert db.get_application(job.id, user_id=OWNER_USER_ID)["follow_ups_done"] == 0


def test_nothing_to_follow_up_without_an_application_waiting(db):
    job = make_job()
    db.save(job, filter_reason=None)
    assert reminders.mark_done(db, job.id, user_id=OWNER_USER_ID,
                               today=date.today()) is None


async def test_the_board_serves_the_reminders_and_takes_one(board):
    client, db = board
    job = make_job(score=80)
    _sent(db, job, 8)

    payload = await (await client.get("/board/api/jobs")).json()
    assert payload["reminders"][job.id]["step"] == 1

    resp = await client.post(f"/board/api/jobs/{job.id}/follow-up/done")
    assert resp.status == 200
    assert (await resp.json())["follow_ups_done"] == 1


async def test_following_up_an_offer_not_applied_to_is_a_conflict(board):
    client, db = board
    job = make_job(score=80)
    db.save(job, filter_reason=None)
    resp = await client.post(f"/board/api/jobs/{job.id}/follow-up/done")
    assert resp.status == 409


# --- interviews --------------------------------------------------------------

async def test_an_interview_is_stored_in_utc_and_exported(board):
    client, db = board
    job = make_job(score=80, company="Back Market", title="Data Engineer")
    _sent(db, job, 3)
    at = (datetime.now(timezone.utc) + timedelta(days=2)).replace(
        hour=13, minute=30, second=0, microsecond=0)
    local = at.astimezone(timezone(timedelta(hours=1))).isoformat()

    resp = await client.post(f"/board/api/jobs/{job.id}/interview",
                             json={"at": local, "place": "Visio; lien, à venir"})
    assert resp.status == 200
    stored = (await resp.json())["application"]
    assert stored["interview_at"] == at.isoformat(timespec="minutes")

    payload = await (await client.get("/board/api/jobs")).json()
    assert payload["interviews"] == [{"job_id": job.id,
                                      "at": stored["interview_at"]}]

    ics = await client.get(f"/board/api/jobs/{job.id}/interview.ics")
    assert ics.status == 200
    assert ics.content_type == "text/calendar"
    text = await ics.text()
    assert f"DTSTART:{at.strftime('%Y%m%dT%H%M%SZ')}" in text
    assert "LOCATION:Visio\\; lien\\, à venir" in text
    assert any(line.startswith("SUMMARY:") and line.endswith("— Back Market")
               for line in text.split("\r\n"))
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))

    every = await (await client.get("/board/api/interviews.ics")).text()
    assert every.count("BEGIN:VEVENT") == 1


async def test_an_interview_time_without_its_zone_is_refused(board):
    client, db = board
    job = make_job(score=80)
    _sent(db, job, 3)
    resp = await client.post(f"/board/api/jobs/{job.id}/interview",
                             json={"at": "2026-11-12T14:30"})
    assert resp.status == 400


async def test_an_interview_can_be_cleared(board):
    client, db = board
    job = make_job(score=80)
    _sent(db, job, 3)
    await client.post(f"/board/api/jobs/{job.id}/interview",
                      json={"at": "2030-01-02T10:00:00+01:00"})
    resp = await client.post(f"/board/api/jobs/{job.id}/interview",
                             json={"at": None})
    assert (await resp.json())["application"]["interview_at"] is None
    assert (await client.get(
        f"/board/api/jobs/{job.id}/interview.ics")).status == 404


def test_long_calendar_lines_are_folded():
    text = reminders.calendar([{
        "job_id": "x", "interview_at": "2030-01-02T09:00:00+00:00",
        "company": "Une société au nom vraiment très long " * 3,
        "title": "Data Engineer", "url": "https://example.com/" + "a" * 120,
        "interview_place": None}], user_id=1)
    lines = text.split("\r\n")
    assert all(len(line.encode()) <= 75 for line in lines)
    assert any(line.startswith(" ") for line in lines)
