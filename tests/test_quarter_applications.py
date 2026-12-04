"""Quarter, project 1: applying from the web.

The status history, the follow-up date, the full set of statuses, and the
application file generated, read and edited from the board under the same
rules as on Telegram.
"""
from datetime import datetime, timedelta, timezone

import pytest
from aiohttp.test_utils import TestClient, TestServer

from src import applications, migrations
from src.database import FOLLOW_UP_DAYS, Database, advances
from src.desk.api import add_routes
from tests.conftest import make_job
from tests.user_fixtures import app_as, make_user


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "q.db"))


def _saved(db, **kwargs):
    job = make_job(**kwargs)
    db.save(job, filter_reason=None)
    return job


# --- statuses and history ----------------------------------------------------

def test_every_move_is_logged_once_with_its_source(db):
    job = _saved(db)
    db.record_application(job.id, "/x.md", user_id=1, source="telegram")
    db.set_application_status(job.id, "sent", user_id=1, source="web")
    db.set_application_status(job.id, "sent", user_id=1, source="web")  # replay
    db.set_application_status(job.id, "interview", user_id=1, source="gmail")
    db.record_application(job.id, "/y.md", user_id=1)  # regenerated: no move

    events = db.get_application(job.id, user_id=1)["events"]
    assert [(e["status"], e["source"]) for e in events] == [
        ("prepared", "telegram"), ("sent", "web"), ("interview", "gmail")]
    assert db.get_application_status(job.id, user_id=1) == "interview"


def test_an_unknown_source_is_refused(db):
    job = _saved(db)
    with pytest.raises(ValueError):
        db.set_application_status(job.id, "sent", user_id=1, source="fax")


def test_sending_sets_the_follow_up_a_week_later_and_moving_on_clears_it(db):
    job = _saved(db)
    monday = datetime(2026, 11, 2, 9, tzinfo=timezone.utc)
    db.set_application_status(job.id, "sent", user_id=1, at=monday)
    expected = (monday + timedelta(days=FOLLOW_UP_DAYS)).date().isoformat()
    assert db.get_follow_ups(user_id=1) == {job.id: expected}

    db.set_application_status(job.id, "interview", user_id=1)
    assert db.get_follow_ups(user_id=1) == {}


def test_the_follow_up_can_be_moved_or_cleared_by_hand(db):
    job = _saved(db)
    assert db.set_follow_up(job.id, "2026-12-01", user_id=1) is False
    db.set_application_status(job.id, "sent", user_id=1)
    assert db.set_follow_up(job.id, "2026-12-01", user_id=1) is True
    assert db.get_follow_ups(user_id=1) == {job.id: "2026-12-01"}
    db.set_follow_up(job.id, None, user_id=1)
    assert db.get_follow_ups(user_id=1) == {}


@pytest.mark.parametrize("current, target, expected", [
    ("interview", "offer", True),
    ("offer", "accepted", True),
    ("accepted", "interview", False),
    ("interview", "withdrawn", True),
    ("withdrawn", "interview", False),   # an exit is final for email
    ("rejected", "withdrawn", False),
])
def test_offer_accepted_and_withdrawn_follow_the_monotony_rule(
        current, target, expected):
    assert advances(current, target) is expected


def test_finished_applications_are_no_longer_mail_candidates(db):
    alive, signed, dropped = (_saved(db, url=f"https://x.test/{i}")
                              for i in range(3))
    db.set_application_status(alive.id, "sent", user_id=1)
    db.set_application_status(signed.id, "accepted", user_id=1)
    db.set_application_status(dropped.id, "withdrawn", user_id=1)

    open_ids = {a["job_id"] for a in db.get_open_applications(user_id=1)}
    assert open_ids == {alive.id}
    candidates = {c["job_id"] for c in db.get_mail_candidates(user_id=1)}
    assert signed.id not in candidates and dropped.id not in candidates


def test_the_pipeline_orders_offer_and_accepted_after_the_reply(db):
    order = ["accepted", "sent", "offer", "prepared"]
    for i, status in enumerate(order):
        job = _saved(db, url=f"https://x.test/{i}")
        db.set_application_status(job.id, status, user_id=1)
    assert [s for _, s, _ in db.get_pipeline(user_id=1)] == [
        "prepared", "sent", "offer", "accepted"]


def test_migration_47_gives_existing_applications_their_first_event(db):
    job = _saved(db)
    with db._conn() as conn:
        conn.execute("DROP TABLE application_events")
        conn.execute(
            "INSERT INTO applications (user_id, job_id, generated_at, status,"
            " status_at) VALUES (1, ?, '2026-10-01T08:00:00+00:00', 'sent',"
            " '2026-10-02T08:00:00+00:00')", (job.id,))
        migrations._m47_application_events(conn)
        rows = conn.execute(
            "SELECT status, at, source FROM application_events").fetchall()
    assert [tuple(r) for r in rows] == [
        ("sent", "2026-10-02T08:00:00+00:00", "backfill")]


# --- the file service --------------------------------------------------------

class _FakeLLM:
    def __init__(self, text="# Dossier\n\nLettre."):
        self.text = text
        self.calls = []

    async def build_application(self, job, profile=None, *, user_id=None,
                                language=None):
        self.calls.append((job.id, profile, user_id, language))
        return self.text


def _owner(db):
    from src.users import UserRepository
    return UserRepository(db).get(1)






def test_a_stored_path_outside_the_account_folder_is_not_followed(db, tmp_path):
    job = _saved(db)
    secret = tmp_path / "secret.md"
    secret.write_text("not yours")
    db.record_application(job.id, str(secret), user_id=1)
    assert applications.read(db, 1, job.id,
                             letters_dir=str(tmp_path / "letters")) is None
    # Saving writes inside the account's folder, never over the stray path.
    path = applications.save(db, 1, job, "mine",
                             letters_dir=str(tmp_path / "letters"))
    assert secret.read_text() == "not yours"
    assert path.parent == tmp_path / "letters" / "1"


def test_saving_an_edit_creates_the_application_when_missing(db, tmp_path):
    job = _saved(db)
    applications.save(db, 1, job, "Ma lettre", letters_dir=str(tmp_path))
    assert db.get_application_status(job.id, user_id=1) == "prepared"
    assert applications.read(db, 1, job.id,
                             letters_dir=str(tmp_path)) == "Ma lettre"


# --- the routes --------------------------------------------------------------

@pytest.fixture
async def board(tmp_path):
    db = Database(str(tmp_path / "api.db"))
    app = app_as(db)
    llm = _FakeLLM()
    add_routes(app, db, llm=llm, letters_dir=str(tmp_path / "letters"))
    async with TestClient(TestServer(app)) as client:
        yield client, db, llm




async def test_an_empty_or_huge_edit_is_refused(board):
    client, db, _ = board
    job = _saved(db)
    for text in ("   ", "x" * (applications.MAX_DOSSIER_CHARS + 1)):
        resp = await client.put(f"/board/api/jobs/{job.id}/dossier",
                                json={"text": text})
        assert resp.status == 400




async def test_without_a_model_the_board_says_so(tmp_path):
    db = Database(str(tmp_path / "api.db"))
    app = app_as(db)
    add_routes(app, db)
    job = _saved(db)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(f"/board/api/jobs/{job.id}/dossier")
        assert resp.status == 503
        resp = await client.get(f"/board/api/jobs/{job.id}/application")
        assert (await resp.json())["can_generate"] is False


async def test_the_board_moves_an_application_forward_and_to_the_exits(board):
    client, db, _ = board
    job = _saved(db)
    for status in ("sent", "interview", "offer", "accepted"):
        resp = await client.post(f"/board/api/jobs/{job.id}/status",
                                 json={"status": status})
        assert resp.status == 200, status
    resp = await client.post(f"/board/api/jobs/{job.id}/status",
                             json={"status": "interview"})
    assert resp.status == 409
    assert "Proposition acceptée" in (await resp.json())["error"]


async def test_the_follow_up_route_validates_the_date(board):
    client, db, _ = board
    job = _saved(db)
    db.set_application_status(job.id, "sent", user_id=1)
    resp = await client.post(f"/board/api/jobs/{job.id}/follow-up",
                             json={"date": "demain"})
    assert resp.status == 400
    resp = await client.post(f"/board/api/jobs/{job.id}/follow-up",
                             json={"date": "2026-12-01"})
    assert resp.status == 200
    listing = await (await client.get("/board/api/jobs")).json()
    assert listing["follow_ups"] == {job.id: "2026-12-01"}


async def test_another_account_never_sees_my_file(tmp_path):
    db = Database(str(tmp_path / "api.db"))
    other = make_user(db)
    job = _saved(db)
    applications.save(db, 1, job, "privé", letters_dir=str(tmp_path / "l"))
    app = app_as(db, other.id)
    add_routes(app, db, letters_dir=str(tmp_path / "l"))
    async with TestClient(TestServer(app)) as client:
        payload = await (await client.get(
            f"/board/api/jobs/{job.id}/application")).json()
    assert payload["dossier"] is None and payload["application"] is None


# --- the file as sent ----------------------------------------------------------

def test_sending_keeps_a_copy_of_the_file_as_it_went(db, tmp_path):
    job = _saved(db)
    letters = str(tmp_path / "letters")
    applications.save(db, 1, job, "Version envoyée", letters_dir=letters)
    copy = applications.snapshot_sent(db, 1, job.id, letters_dir=letters, day="2026-11-26")
    applications.save(db, 1, job, "Version retouchée après", letters_dir=letters)
    # Sending again the same day keeps the first copy.
    applications.snapshot_sent(db, 1, job.id, letters_dir=letters, day="2026-11-26")
    assert copy is not None and copy.read_text(encoding="utf-8") == "Version envoyée"
    assert applications.sent_copies(db, 1, job.id, letters_dir=letters) == [
        {"day": "2026-11-26", "chars": len("Version envoyée")}]
    assert applications.read_sent(db, 1, job.id, "2026-11-26", letters_dir=letters) == "Version envoyée"
    assert applications.read_sent(db, 1, job.id, "../../etc", letters_dir=letters) is None


def test_no_file_no_copy(db, tmp_path):
    job = _saved(db)
    assert applications.snapshot_sent(db, 1, job.id, letters_dir=str(tmp_path), day="2026-11-26") is None
    assert applications.sent_copies(db, 1, job.id, letters_dir=str(tmp_path)) == []


async def test_moving_to_sent_on_the_board_keeps_the_copy(board, tmp_path):
    client, db, _ = board
    job = _saved(db)
    resp = await client.put(f"/board/api/jobs/{job.id}/dossier", json={"text": "Ma lettre"})
    assert resp.status == 200
    resp = await client.post(f"/board/api/jobs/{job.id}/status", json={"status": "sent"})
    assert resp.status == 200
    payload = await (await client.get(f"/board/api/jobs/{job.id}/application")).json()
    assert len(payload["sent"]) == 1
    day = payload["sent"][0]["day"]
    resp = await client.get(f"/board/api/jobs/{job.id}/sent/{day}")
    assert resp.status == 200 and await resp.text() == "Ma lettre"
    assert (await client.get(f"/board/api/jobs/{job.id}/sent/2000-01-01")).status == 404
