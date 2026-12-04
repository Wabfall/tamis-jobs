"""What the reader says of an offer beyond the rating (2026-12-04).

"To apply" apart from the rating, an expired ad taken off the board, and two
offers reported as one — with what the detection learns from the reports.
"""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from aiohttp.test_utils import TestClient, TestServer

from src import migrations
from src.database import Database
from src.dedup import (company_key, deduplicate, learned_aliases, same_opening,
                       title_tokens)
from src.desk.api import add_routes
from src.users import OWNER_USER_ID
from tests.conftest import make_job
from tests.user_fixtures import app_as

AD = (" ".join(f"word{i}" for i in range(60)) +
      " we build data pipelines in python and dbt for the finance team, "
      "you will own the warehouse and the models that feed every dashboard")


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "jobs.db"))


@pytest.fixture
async def board(tmp_path):
    db = Database(str(tmp_path / "api.db"))
    app = app_as(db)
    add_routes(app, db)
    async with TestClient(TestServer(app)) as client:
        yield client, db


def _saved(db, **kwargs):
    job = make_job(score=kwargs.pop("score", 70), **kwargs)
    db.save(job, filter_reason=None)
    return job


def _board_ids(db):
    return {job.id for job, _, _ in db.get_board(user_id=OWNER_USER_ID)}


# --- to apply ----------------------------------------------------------------

def test_the_shortlist_is_apart_from_the_rating(db):
    job = _saved(db)
    db.record_rating(job.id, 5, user_id=OWNER_USER_ID)
    assert db.get_shortlist_ids(user_id=OWNER_USER_ID) == []

    db.set_shortlisted(job.id, True, user_id=OWNER_USER_ID)
    db.set_shortlisted(job.id, True, user_id=OWNER_USER_ID)   # idempotent
    assert db.get_shortlist_ids(user_id=OWNER_USER_ID) == [job.id]

    db.set_shortlisted(job.id, False, user_id=OWNER_USER_ID)
    assert db.get_shortlist_ids(user_id=OWNER_USER_ID) == []
    assert db.get_feedback(job.id, user_id=OWNER_USER_ID).rating == 5


def test_the_migration_keeps_the_workbench_as_it_was(db):
    """Every verdict the Workbench showed (3 and more, old thumbs up) is on
    the shortlist after the deployment; the noes are not."""
    up, meh, down = (_saved(db, url=f"https://x/{n}") for n in range(3))
    db.record_rating(up.id, 4, user_id=OWNER_USER_ID)
    db.record_rating(meh.id, 3, user_id=OWNER_USER_ID)
    db.record_rating(down.id, 2, user_id=OWNER_USER_ID)
    conn = sqlite3.connect(db._path)
    conn.execute("DELETE FROM shortlist")
    migrations._m53_shortlist_closed_duplicates(conn)
    conn.commit()
    conn.close()

    assert set(db.get_shortlist_ids(user_id=OWNER_USER_ID)) == {up.id, meh.id}


# --- expired -----------------------------------------------------------------

def test_a_closed_offer_leaves_the_board_and_comes_back(db):
    job = _saved(db)
    assert db.set_closed(job.id, True, user_id=OWNER_USER_ID)
    assert job.id not in _board_ids(db)

    db.set_closed(job.id, False, user_id=OWNER_USER_ID)
    assert job.id in _board_ids(db)


def test_a_closed_offer_one_applied_to_stays(db):
    """The follow-up of an application must not vanish with the ad."""
    job = _saved(db)
    db.set_application_status(job.id, "sent", user_id=OWNER_USER_ID, source="web")
    db.set_closed(job.id, True, user_id=OWNER_USER_ID)
    assert job.id in _board_ids(db)


def test_closing_an_unknown_offer_says_so(db):
    assert db.set_closed("nope", True, user_id=OWNER_USER_ID) is False


# --- duplicates by hand ------------------------------------------------------

def test_a_reported_duplicate_hides_the_aggregator_copy(db):
    ats = _saved(db, source="greenhouse", url="https://gh/1")
    copy = _saved(db, source="jobspy", url="https://linkedin/1",
                  title="Data Engineer - Finance")

    kept, hidden = db.report_duplicate(copy.id, ats.id, user_id=OWNER_USER_ID)

    assert (kept, hidden) == (ats.id, copy.id)
    assert db.get_filter_reason(copy.id) == f"duplicate:{ats.id}"
    assert _board_ids(db) == {ats.id}


def test_the_offer_someone_worked_on_is_the_one_kept(db):
    ats = _saved(db, source="greenhouse", url="https://gh/1")
    copy = _saved(db, source="jobspy", url="https://linkedin/1")
    db.set_application_status(copy.id, "sent", user_id=OWNER_USER_ID, source="web")

    kept, hidden = db.report_duplicate(ats.id, copy.id, user_id=OWNER_USER_ID)

    assert (kept, hidden) == (copy.id, ats.id)


def test_the_verdict_follows_the_job_to_the_kept_offer(db):
    ats = _saved(db, source="greenhouse", url="https://gh/1")
    copy = _saved(db, source="jobspy", url="https://linkedin/1")
    db.record_rating(copy.id, 2, user_id=OWNER_USER_ID)
    db.set_shortlisted(copy.id, True, user_id=OWNER_USER_ID)
    # The rating makes the copy the touched one: a prepared file on the ATS
    # offer keeps it the keeper.
    db.set_application_status(ats.id, "prepared", user_id=OWNER_USER_ID, source="web")

    kept, _ = db.report_duplicate(copy.id, ats.id, user_id=OWNER_USER_ID)

    assert kept == ats.id
    assert db.get_feedback(ats.id, user_id=OWNER_USER_ID).rating == 2
    assert db.get_shortlist_ids(user_id=OWNER_USER_ID) == [ats.id]


def test_two_applications_cannot_be_merged(db):
    a = _saved(db, url="https://gh/1")
    b = _saved(db, url="https://gh/2")
    for job in (a, b):
        db.set_application_status(job.id, "sent", user_id=OWNER_USER_ID, source="web")
    with pytest.raises(ValueError):
        db.report_duplicate(a.id, b.id, user_id=OWNER_USER_ID)


def test_a_report_can_be_undone(db):
    a = _saved(db, url="https://gh/1")
    b = _saved(db, source="jobspy", url="https://linkedin/1")
    _, hidden = db.report_duplicate(a.id, b.id, user_id=OWNER_USER_ID)

    assert db.undo_duplicate(hidden) == a.id
    assert _board_ids(db) == {a.id, b.id}
    assert db.undo_duplicate(hidden) is None


def test_the_same_ad_published_again_finds_the_kept_offer(db):
    """The reported copy comes back under a new URL: the cycle sees its
    fingerprint on the hidden row and leads to the offer it was merged into."""
    ats = _saved(db, source="greenhouse", url="https://gh/1",
                 company="Acme", title="Data Engineer")
    copy = _saved(db, source="jobspy", url="https://linkedin/1",
                  company="Acme Payments Platform", title="Data Platform Builder")
    db.report_duplicate(copy.id, ats.id, user_id=OWNER_USER_ID)

    again = make_job(source="jobspy", url="https://linkedin/2",
                     company="Acme Payments Platform", title="Data Platform Builder")

    assert db.find_twin(again) == ats.id


# --- the detection -----------------------------------------------------------

def test_company_spellings_fold():
    assert company_key("Doctolib France SAS") == company_key("Doctolib")
    assert company_key("Glovo Spain S.L.") == company_key("Glovo")
    assert company_key("Qonto") != company_key("Algolia")


def test_title_words_ignore_order_gender_and_contract():
    assert title_tokens("Engineer, Data (H/F) - CDI") == title_tokens("Data Engineer")


def test_same_opening_across_spellings_and_word_order():
    a = make_job(company="Doctolib", title="Data Engineer (F/H)", location="Paris")
    b = make_job(source="jobspy", url="https://li/1", company="Doctolib France SAS",
                 title="Engineer, Data - CDI", location="")
    assert same_opening(a, b)


def test_seniority_keeps_two_openings_apart():
    a = make_job(title="Senior Data Engineer", description=AD)
    b = make_job(url="https://x/2", title="Data Engineer", description=AD)
    assert not same_opening(a, b)


def test_two_known_cities_are_two_openings():
    a = make_job(location="Paris")
    b = make_job(url="https://x/2", location="Lyon")
    assert not same_opening(a, b)


def test_a_reworded_title_needs_the_same_ad_text():
    a = make_job(title="Data Engineer Python", description=AD)
    same_text = make_job(url="https://x/2", title="Data Engineer Python dbt",
                         description="Apply now. " + AD)
    other_text = make_job(url="https://x/3", title="Data Engineer Python dbt",
                          description=" ".join(f"other{i}" for i in range(80)))
    assert same_opening(a, same_text)
    assert not same_opening(a, other_text)


def test_deduplicate_merges_near_twins_keeping_the_ats():
    ats = make_job(source="greenhouse", url="https://gh/1",
                   company="Doctolib", title="Data Engineer (F/H)")
    copy = make_job(source="jobspy", url="https://li/1",
                    company="Doctolib France SAS", title="Engineer, Data")
    assert [j.source for j in deduplicate([copy, ats])] == ["greenhouse"]


def test_aliases_learned_from_reports():
    aliases = learned_aliases([("BigCorp Payments", "BigCorp"),
                               ("BC Pay", "BigCorp Payments")])
    assert company_key("BC Pay", aliases) == company_key("BigCorp")
    assert company_key("BigCorp Payments", aliases) == company_key("BigCorp")
    # A contradicting report does not loop.
    assert learned_aliases([("A1", "B2"), ("B2", "A1")]) == {"a1": "b2"}


def test_find_twin_uses_the_learned_spelling(db):
    kept = _saved(db, company="BigCorp", title="Analytics Engineer")
    newcomer = make_job(source="jobspy", url="https://li/9",
                        company="BigCorp Payments", title="Analytics Engineer")
    assert db.find_twin(newcomer) is None
    aliases = learned_aliases([("BigCorp Payments", "BigCorp")])
    assert db.find_twin(newcomer, aliases) == kept.id


def test_find_twin_ignores_old_offers(db):
    old = make_job(company="Doctolib", title="Data Engineer",
                   first_seen=datetime.now(timezone.utc) - timedelta(days=90))
    db.save(old, filter_reason=None)
    newcomer = make_job(source="jobspy", url="https://li/1",
                        company="Doctolib France SAS", title="Engineer, Data")
    assert db.find_twin(newcomer) is None


# --- the routes --------------------------------------------------------------

async def test_the_list_carries_the_shortlist(board):
    client, db = board
    job = _saved(db)
    resp = await client.post(f"/board/api/jobs/{job.id}/shortlist")
    assert resp.status == 200
    payload = await (await client.get("/board/api/jobs")).json()
    assert payload["shortlist"] == [job.id]

    await client.delete(f"/board/api/jobs/{job.id}/shortlist")
    payload = await (await client.get("/board/api/jobs")).json()
    assert payload["shortlist"] == []


async def test_closing_through_the_board(board):
    client, db = board
    job = _saved(db)
    assert (await client.post(f"/board/api/jobs/{job.id}/closed")).status == 200
    assert (await (await client.get("/board/api/jobs")).json())["count"] == 0
    assert (await client.delete(f"/board/api/jobs/{job.id}/closed")).status == 200
    assert (await (await client.get("/board/api/jobs")).json())["count"] == 1


async def test_reporting_and_undoing_a_duplicate_through_the_board(board):
    client, db = board
    ats = _saved(db, url="https://gh/1")
    copy = _saved(db, source="jobspy", url="https://li/1")

    resp = await client.post(f"/board/api/jobs/{copy.id}/duplicate",
                             json={"of": ats.id})
    assert resp.status == 200
    assert await resp.json() == {"kept": ats.id, "hidden": copy.id}
    assert (await (await client.get("/board/api/jobs")).json())["count"] == 1

    resp = await client.delete(f"/board/api/jobs/{copy.id}/duplicate")
    assert resp.status == 200
    assert (await (await client.get("/board/api/jobs")).json())["count"] == 2


async def test_a_duplicate_needs_another_offer(board):
    client, db = board
    job = _saved(db)
    assert (await client.post(f"/board/api/jobs/{job.id}/duplicate",
                              json={})).status == 400
    assert (await client.post(f"/board/api/jobs/{job.id}/duplicate",
                              json={"of": "missing"})).status == 404


async def test_two_applications_answer_conflict(board):
    client, db = board
    a = _saved(db, url="https://gh/1")
    b = _saved(db, url="https://gh/2")
    for job in (a, b):
        db.set_application_status(job.id, "sent", user_id=OWNER_USER_ID, source="web")
    resp = await client.post(f"/board/api/jobs/{a.id}/duplicate", json={"of": b.id})
    assert resp.status == 409


async def test_someone_elses_manual_offer_cannot_be_closed(board):
    client, db = board
    job = _saved(db)
    with db._conn() as conn:
        conn.execute("INSERT INTO users (id, email, display_name, password_hash,"
                     " created_at) VALUES (77, 'x@example.com', 'X', '!', '2026-01-01')")
        conn.execute("UPDATE jobs SET added_by = 77 WHERE id = ?", (job.id,))
    assert (await client.post(f"/board/api/jobs/{job.id}/closed")).status == 404
