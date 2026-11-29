"""The board routes.

aiohttp's TestClient/TestServer, not pytest-aiohttp: pytest.ini declares
asyncio_mode = auto with pytest-asyncio, and the two plugins fight over the
event loop.
"""
from datetime import datetime, timezone

import pytest
from aiohttp.test_utils import TestClient, TestServer

from src.database import Database
from src.desk.api import add_routes
from src.models import Verdict
from tests.conftest import make_job
from tests.user_fixtures import app_as


@pytest.fixture
async def board(tmp_path):
    db = Database(str(tmp_path / "api.db"))
    app = app_as(db)
    add_routes(app, db)
    async with TestClient(TestServer(app)) as client:
        yield client, db


async def test_the_list_gives_the_board(board):
    client, db = board
    job = make_job(score=84, title="Analytics Engineer")
    db.save(job, filter_reason=None)

    resp = await client.get("/board/api/jobs")

    assert resp.status == 200
    payload = await resp.json()
    assert payload["count"] == 1
    assert payload["jobs"][0]["title"] == "Analytics Engineer"
    assert payload["read_at"]          # the page shows the reading time


async def test_the_list_says_whether_the_expectations_were_saved(board):
    """The board shows "Set your expectations" until the form is saved: an
    unsaved account is not served, its order is not its own."""
    from src import user_prefs
    from src.users import OWNER_USER_ID
    client, db = board

    before = await (await client.get("/board/api/jobs")).json()
    user_prefs.save(db, OWNER_USER_ID, user_prefs.UserPreferences())
    after = await (await client.get("/board/api/jobs")).json()

    assert before["preferences_saved"] is False
    assert after["preferences_saved"] is True


async def test_the_region_filter_follows_the_readers_zones(board):
    """Each account its own geography: a reader whose zone is Madrid sees a
    Madrid option, not the owner's western France."""
    from src import user_prefs
    from src.users import OWNER_USER_ID
    client, db = board
    db.save(make_job(score=70, location="Madrid", country="ES",
                     url="https://example.com/1"), filter_reason=None)
    db.save(make_job(score=70, location="Lyon",
                     url="https://example.com/2"), filter_reason=None)
    user_prefs.save(db, OWNER_USER_ID, user_prefs.UserPreferences(zones=[
        {"place": "es:city:madrid", "radius_km": 0, "bonus": 10,
         "excluded": False}]))

    payload = await (await client.get("/board/api/jobs")).json()

    assert {j["location"]: j["region"] for j in payload["jobs"]} == {
        "Madrid": "zone:es:city:madrid", "Lyon": "country:fr"}
    assert [m["value"] for m in payload["regions"]] == [
        "zone:es:city:madrid", "country:fr"]


async def test_the_list_is_empty_not_broken_on_a_fresh_database(board):
    client, _ = board

    resp = await client.get("/board/api/jobs")

    assert resp.status == 200
    assert (await resp.json())["jobs"] == []


async def test_the_detail_gives_the_summary_and_the_risks(board):
    client, db = board
    job = make_job(score=70)
    job.summary = "Un resume."
    job.risks = ["stack legacy"]
    db.save(job, filter_reason=None)

    resp = await client.get(f"/board/api/jobs/{job.id}")

    assert resp.status == 200
    payload = await resp.json()
    assert payload["summary"] == "Un resume."
    assert payload["risks"] == ["stack legacy"]


async def test_the_detail_of_an_unknown_posting_is_404_not_500(board):
    client, _ = board

    resp = await client.get("/board/api/jobs/inconnue")

    assert resp.status == 404


async def test_the_page_is_served(board):
    client, _ = board

    resp = await client.get("/board")

    assert resp.status == 200
    assert resp.content_type == "text/html"
    assert "board.js" in await resp.text()


async def test_the_script_is_served(board):
    client, _ = board

    resp = await client.get("/board/board.js")

    assert resp.status == 200
    # Type declared explicitly: `mimetypes` reads the Windows registry, which
    # sometimes returns text/plain for .js — and a browser then refuses to run
    # it, without anything on the server side looking broken.
    assert resp.content_type == "application/javascript"


@pytest.mark.parametrize("asset, content_type", [
    ("design-system.css", "text/css"),
    ("dashboard.css", "text/css"),
    ("board.css", "text/css"),
    ("prospection.css", "text/css"),
    ("opportunities.css", "text/css"),
    ("shell.js", "application/javascript"),
    ("InterVariable.woff2", "font/woff2"),
])
async def test_the_shared_design_system_assets_are_served(board, asset, content_type):
    client, _ = board

    resp = await client.get(f"/board/{asset}")

    assert resp.status == 200
    assert resp.content_type == content_type


@pytest.mark.parametrize("path", [
    "/board/board.js",
    "/board/preferences.js",
    "/board/preferences.css",
    "/board/shell.js",
    "/board/design-system.css",
])
async def test_static_files_are_revalidated_after_a_deployment(board, path):
    client, _ = board

    resp = await client.get(path)

    # Without a directive, the browser kept a script by heuristic and ran the
    # previous version against the new page (`no-cache` HTML): a missing node,
    # a TypeError, and the page waited forever. `no-cache` revalidates through
    # ETag/Last-Modified: a 304 as long as the file has not changed.
    assert resp.status == 200
    assert resp.headers["Cache-Control"] == "no-cache"


async def test_the_static_asset_route_exposes_only_the_allowlist(board):
    client, _ = board

    assert (await client.get("/board/secret.txt")).status == 404


async def test_the_page_answers_with_or_without_the_trailing_slash(board):
    """aiohttp does not normalise the trailing slash. A bookmark on /board/
    returned 404, which cannot be told apart from a badly deployed board."""
    client, _ = board

    assert (await client.get("/board")).status == 200
    assert (await client.get("/board/")).status == 200


async def test_a_rating_is_written(board):
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)

    resp = await client.post(f"/board/api/jobs/{job.id}/verdict",
                             json={"rating": 5})

    assert resp.status == 200
    assert db.get_feedback(job.id, user_id=1) == Verdict(5, "up", [], None)


async def test_a_low_rating_carries_reasons_and_a_sentence(board):
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)

    resp = await client.post(
        f"/board/api/jobs/{job.id}/verdict",
        json={"rating": 2, "reasons": ["esn", "loin"], "comment": "  Regie.  "})

    assert resp.status == 200
    assert db.get_feedback(job.id, user_id=1) == Verdict(2, "down", ["esn", "loin"],
                                              "Regie.")


@pytest.mark.parametrize("rating", [0, 6, "3", None, True, 2.5])
async def test_a_rating_outside_the_scale_is_refused(board, rating):
    """`True` is part of it: in Python True == 1, and a boolean would pass for
    a rating without this refusal."""
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)

    resp = await client.post(f"/board/api/jobs/{job.id}/verdict",
                             json={"rating": rating})

    assert resp.status == 400
    assert db.get_feedback(job.id, user_id=1) == Verdict(None, None, [], None)


async def test_an_unknown_reason_is_refused_without_writing(board):
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)

    resp = await client.post(f"/board/api/jobs/{job.id}/verdict",
                             json={"rating": 2, "reasons": ["trop_bleu"]})

    assert resp.status == 400
    assert db.get_feedback(job.id, user_id=1) == Verdict(None, None, [], None)


async def test_a_high_rating_carries_no_reason(board):
    """The vocabulary is that of rejection: it has nothing to say under a 5."""
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)

    resp = await client.post(f"/board/api/jobs/{job.id}/verdict",
                             json={"rating": 5, "reasons": ["esn"]})

    assert resp.status == 400
    assert db.get_feedback(job.id, user_id=1) == Verdict(None, None, [], None)


async def test_a_sentence_too_long_is_refused(board):
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)

    resp = await client.post(f"/board/api/jobs/{job.id}/verdict",
                             json={"rating": 2, "comment": "x" * 2001})

    assert resp.status == 400
    assert db.get_feedback(job.id, user_id=1) == Verdict(None, None, [], None)


async def test_a_verdict_on_an_unknown_posting_is_404(board):
    client, _ = board

    resp = await client.post("/board/api/jobs/inconnue/verdict",
                             json={"rating": 3})

    assert resp.status == 404


async def test_a_body_that_is_not_json_is_400_not_500(board):
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)

    resp = await client.post(f"/board/api/jobs/{job.id}/verdict",
                             data="pas du json")

    assert resp.status == 400


async def test_a_verdict_can_be_withdrawn(board):
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)
    db.record_rating(job.id, 2, reasons=["esn"], comment="Regie.", user_id=1)

    resp = await client.delete(f"/board/api/jobs/{job.id}/verdict")

    assert resp.status == 204
    assert db.get_feedback(job.id, user_id=1) == Verdict(None, None, [], None)


async def test_withdrawing_a_verdict_never_given_is_not_an_error(board):
    """The page can replay a DELETE without having to know where it stands."""
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)

    resp = await client.delete(f"/board/api/jobs/{job.id}/verdict")

    assert resp.status == 204


async def test_marking_a_posting_sent_puts_it_in_the_pipeline(board):
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)

    resp = await client.post(f"/board/api/jobs/{job.id}/status",
                             json={"status": "sent"})

    assert resp.status == 200
    assert db.get_application_status(job.id, user_id=1) == "sent"


@pytest.mark.parametrize("current", ["acknowledged", "interview",
                                     "answered", "rejected"])
async def test_marking_sent_never_moves_an_application_back(board, current):
    """The email moved the application forward; a "Postule" clicked afterwards,
    from a tab opened earlier, must not bring it back to "envoyee".

    Refused, and says why: the page restores its previous state and reports it,
    rather than showing a write that did not happen.
    """
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, current, user_id=1)

    resp = await client.post(f"/board/api/jobs/{job.id}/status",
                             json={"status": "sent"})

    assert resp.status == 409
    assert (await resp.json())["status"] == current
    assert db.get_application_status(job.id, user_id=1) == current


async def test_marking_sent_a_prepared_application_moves_it_on(board):
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "prepared", user_id=1)

    resp = await client.post(f"/board/api/jobs/{job.id}/status",
                             json={"status": "sent"})

    assert resp.status == 200
    assert db.get_application_status(job.id, user_id=1) == "sent"


async def test_an_unknown_status_is_refused_without_writing(board):
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)

    resp = await client.post(f"/board/api/jobs/{job.id}/status",
                             json={"status": "envoyee"})

    assert resp.status == 400
    assert db.get_application_status(job.id, user_id=1) is None


async def test_prepared_does_not_undo_a_sent_application_without_force(board):
    """A stale click must not move a sent application back: only an explicit
    correction (`force`) does, and it is logged like any move."""
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)

    resp = await client.post(f"/board/api/jobs/{job.id}/status",
                             json={"status": "prepared"})
    assert resp.status == 409
    assert db.get_application_status(job.id, user_id=1) == "sent"

    resp = await client.post(f"/board/api/jobs/{job.id}/status",
                             json={"status": "prepared", "force": True})
    assert resp.status == 200
    assert db.get_application_status(job.id, user_id=1) == "prepared"
    events = db.get_application(job.id, user_id=1)["events"]
    assert [(e["status"], e["source"]) for e in events] == [
        ("sent", "web"), ("prepared", "web")]


async def test_crossing_a_band_through_the_page_drops_the_old_reasons(board):
    """Checks the full round trip: the page sends no reason when the rating
    changes band, and it is the database that must drop the old ones."""
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)
    await client.post(f"/board/api/jobs/{job.id}/verdict",
                      json={"rating": 2, "reasons": ["loin", "esn"]})

    resp = await client.post(f"/board/api/jobs/{job.id}/verdict",
                             json={"rating": 5})

    assert resp.status == 200
    assert db.get_feedback(job.id, user_id=1) == Verdict(5, "up", [], None)


@pytest.mark.parametrize("status", ["sent", "answered", "rejected"])
async def test_every_clickable_status_can_be_posed(board, status):
    """Only "sent" was covered. The panel's two other buttons went through a
    path nothing checked."""
    client, db = board
    job = make_job(score=70)
    db.save(job, filter_reason=None)

    resp = await client.post(f"/board/api/jobs/{job.id}/status",
                             json={"status": status})

    assert resp.status == 200
    assert db.get_application_status(job.id, user_id=1) == status


async def test_the_board_lists_what_a_mail_is_waiting_on(board):
    """An application with an email awaiting confirmation carries a badge: it
    is the only way to see it without opening Telegram."""
    client, db = board
    job = make_job(score=80)
    db.save(job, filter_reason=None)
    db.record_email_event(
        message_id="m1", thread_id="t1",
        received_at=datetime.now(timezone.utc), sender="rh@qonto.com",
        subject="Entretien ?", job_id=job.id, intent="interview",
        confidence="low",
     user_id=1)

    payload = await (await client.get("/board/api/jobs")).json()

    assert payload["pending_mail"] == [job.id]


async def test_the_board_says_nothing_when_no_mail_is_waiting(board):
    client, db = board
    db.save(make_job(score=80), filter_reason=None)

    payload = await (await client.get("/board/api/jobs")).json()

    assert payload["pending_mail"] == []


async def test_only_the_awaited_job_is_named(board):
    """Two jobs on the board, a single pending email: the badge must not land
    on the neighbour. With a single job, returning the whole board would pass
    for correct."""
    client, db = board
    expected = make_job(score=80, url="https://boards.greenhouse.io/a/1")
    neighbour = make_job(score=80, url="https://boards.greenhouse.io/b/2")
    db.save(expected, filter_reason=None)
    db.save(neighbour, filter_reason=None)
    db.record_email_event(
        message_id="m1", thread_id="t1",
        received_at=datetime.now(timezone.utc), sender="rh@qonto.com",
        subject="Entretien ?", job_id=expected.id, intent="interview",
        confidence="low",
     user_id=1)

    payload = await (await client.get("/board/api/jobs")).json()

    assert payload["pending_mail"] == [expected.id]


async def test_a_mail_that_proposes_nothing_raises_no_chip(board):
    """An `other` is recorded without proposing anything: there is no question,
    hence no badge. The email is nevertheless matched to the job and never
    decided — that is the only thing keeping it off the board."""
    client, db = board
    job = make_job(score=80)
    db.save(job, filter_reason=None)
    db.record_email_event(
        message_id="m1", thread_id="t1",
        received_at=datetime.now(timezone.utc), sender="rh@qonto.com",
        subject="Newsletter", job_id=job.id, intent="other",
        confidence="high",
     user_id=1)

    payload = await (await client.get("/board/api/jobs")).json()

    assert payload["pending_mail"] == []


async def test_the_board_carries_the_preferences_page(board):
    """`main()` only grafts `desk.api.add_routes`: if the preferences are not
    there, they do not exist in production."""
    client, _ = board

    resp = await client.get("/board/preferences")

    assert resp.status == 200
    assert resp.content_type == "text/html"



async def test_saved_views_are_kept_per_account(board):
    """A name on a query string, read back on another device."""
    client, db = board
    assert (await (await client.get("/board/api/views")).json()) == {"views": []}

    resp = await client.put("/board/api/views", json={"views": [
        {"name": " Missions fraîches ", "query": "?lane=contractor&sort=fresh"}]})

    assert resp.status == 200
    assert (await (await client.get("/board/api/views")).json())["views"] == [
        {"name": "Missions fraîches", "query": "lane=contractor&sort=fresh"}]


@pytest.mark.parametrize("views", [
    "f=up",
    [{"name": "", "query": "f=up"}],
    [{"name": "x" * 41, "query": "f=up"}],
    [{"name": "a", "query": "f=up"}] * 13,
])
async def test_a_malformed_list_of_views_is_refused(board, views):
    client, db = board
    resp = await client.put("/board/api/views", json={"views": views})
    assert resp.status == 400
    assert (await (await client.get("/board/api/views")).json())["views"] == []


async def test_the_search_reads_the_summary_and_the_technologies(board):
    """The page filters title, company and place on its own rows; the
    summary and the technologies are searched here."""
    client, db = board
    by_stack = make_job(score=70, url="https://example.com/1")
    by_stack.technologies = ["dbt", "Snowflake"]
    by_summary = make_job(score=70, url="https://example.com/2")
    by_summary.summary = "Construire la plateforme de données du club."
    neither = make_job(score=70, url="https://example.com/3")
    for job in (by_stack, by_summary, neither):
        db.save(job, filter_reason=None)

    stack = await (await client.get("/board/api/search?q=DBT")).json()
    summary = await (await client.get("/board/api/search?q=plateforme")).json()
    short = await (await client.get("/board/api/search?q=d")).json()
    wildcard = await (await client.get("/board/api/search?q=%25")).json()

    assert stack["ids"] == [by_stack.id]
    assert summary["ids"] == [by_summary.id]
    assert short["ids"] == []
    assert wildcard["ids"] == []
