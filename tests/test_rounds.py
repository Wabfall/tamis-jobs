"""Interview rounds: each application its own process, edited on the board,
the next round added by an invitation read in the mailbox."""
from datetime import datetime, timedelta, timezone

import pytest
from aiohttp.test_utils import TestClient, TestServer

from src import rounds
from src.database import Database
from src.desk.api import add_routes
from tests.conftest import make_job
from tests.test_mail_pipeline import _application, _cycle, _mail
from tests.user_fixtures import app_as, make_user


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "r.db"))


@pytest.mark.parametrize("text, kind", [
    ("Invitation à un entretien technique", "technical"),
    ("Votre test technique sur Codingame", "case"),
    ("Premier échange avec notre équipe RH", "hr"),
    ("Rencontre avec ton futur manager", "manager"),
    ("Dernier entretien avec le CTO", "final"),
    ("Team fit avec l'équipe data", "team"),
    ("Entretien", "interview"),
])
def test_the_kind_is_guessed_from_the_words(text, kind):
    assert rounds.guess_kind(text) == kind


def test_rounds_are_checked():
    clean = rounds.normalise([{"kind": "hr", "at": "2026-12-10T10:00:00+01:00", "done": True},
                              {"kind": "custom", "label": "  Déjeuner avec l'équipe "}])
    assert clean[0] == {"kind": "hr", "label": "", "at": "2026-12-10T09:00+00:00", "done": True}
    assert clean[1]["label"] == "Déjeuner avec l'équipe"
    for bad in ([{"kind": "nope"}], [{"kind": "custom"}], [{"at": "2026-12-10T10:00"}], "x",
                [{}] * 13):
        with pytest.raises(ValueError):
            rounds.normalise(bad)


def test_the_next_dated_round_ahead():
    now = datetime(2026, 12, 4, tzinfo=timezone.utc)
    later = (now + timedelta(days=3)).isoformat(timespec="minutes")
    sooner = (now + timedelta(days=1)).isoformat(timespec="minutes")
    past = (now - timedelta(days=3)).isoformat(timespec="minutes")
    assert rounds.next_interview([{"at": later}, {"at": sooner}, {"at": past}], now) == sooner
    assert rounds.next_interview([{"at": sooner, "done": True}], now) is None


def test_an_invitation_adds_a_round_once_and_closes_the_one_before():
    first = rounds.add_from_mail([], message_id="m1", text="Premier échange RH")
    assert first == [{"kind": "hr", "label": "", "at": None, "done": False, "source": "mail", "mail": "m1"}]
    second = rounds.add_from_mail(first, message_id="m2", text="Entretien technique jeudi")
    assert [r["kind"] for r in second] == ["hr", "technical"] and second[0]["done"] is True
    assert rounds.add_from_mail(second, message_id="m2", text="again") is None


def test_rounds_mirror_the_next_interview(db):
    job = make_job(url="https://o/9")
    db.save(job, filter_reason=None)
    assert db.set_rounds(job.id, [], user_id=1) is False          # no application
    db.set_application_status(job.id, "interview", user_id=1)
    at = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(timespec="minutes")
    assert db.set_rounds(job.id, [{"kind": "technical", "label": "", "at": at, "done": False}], user_id=1)
    assert db.get_application(job.id, user_id=1)["interview_at"] == at
    assert db.get_rounds_map(user_id=1) == {job.id: db.get_rounds(job.id, user_id=1)}


@pytest.fixture
async def client(db, tmp_path):
    user = make_user(db, "m@x.fr", "M")
    app = app_as(db, user.id)
    add_routes(app, db, letters_dir=str(tmp_path / "l"))
    async with TestClient(TestServer(app)) as c:
        yield c, user


async def test_the_board_writes_and_serves_the_rounds(db, client):
    c, user = client
    job = make_job(url="https://o/7")
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "interview", user_id=user.id)
    resp = await c.post(f"/board/api/jobs/{job.id}/rounds",
                        json={"rounds": [{"kind": "hr", "done": True}, {"kind": "technical"}]})
    assert resp.status == 200
    payload = await (await c.get("/board/api/jobs")).json()
    assert [r["kind"] for r in payload["rounds"][job.id]] == ["hr", "technical"]
    bad = await c.post(f"/board/api/jobs/{job.id}/rounds", json={"rounds": [{"kind": "zzz"}]})
    assert bad.status == 400


async def test_a_sure_invitation_adds_the_round(db):
    job = _application(db, status="sent")
    await _cycle(db, [_mail(subject="Entretien technique — Data Engineer chez Qonto")],
                 [{"intent": "interview", "confidence": "high"}])
    assert db.get_application_status(job.id, user_id=1) == "interview"
    assert [r["kind"] for r in db.get_rounds(job.id, user_id=1)] == ["technical"]
    # The next invitation, the status already at "Interview": one more round.
    await _cycle(db, [_mail(message_id="m2", subject="Data Engineer chez Qonto : rencontre avec l'équipe")],
                 [{"intent": "interview", "confidence": "high"}])
    assert [r["kind"] for r in db.get_rounds(job.id, user_id=1)] == ["technical", "team"]
