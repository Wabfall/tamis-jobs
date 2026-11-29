"""Audit, "this month": per-account profile (bug 2), the panel's personal
reading and its receipt (bug 6), the board link from Telegram (bug 7)."""
from pathlib import Path

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer

from src import user_prefs
from src.database import Database
from src.desk.api import add_routes
from src.llm import ScoreResult
from src.notifier import board_link, job_keyboard
from src.personal_scoring import UserScores, explain, load_scoring_prefs, prescore
from src.scorer import _assemble, assemble_lines
from tests.conftest import make_job
from tests.scoring_fixtures import make_finance, make_user
from tests.user_fixtures import app_as

PROFILE = yaml.safe_load((Path(__file__).parents[1] / "config/profile.example.yaml")
                         .read_text(encoding="utf-8"))


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "month.db"))


# --- bug 2: each account its own profile -----------------------------------

async def _listing(db, user_id):
    app = app_as(db, user_id)
    add_routes(app, db, profile=PROFILE)
    async with TestClient(TestServer(app)) as client:
        return await (await client.get("/board/api/opportunities")).json()


async def test_a_member_never_sees_the_owner_profile(db):
    member = make_user(db, "b@example.com")

    data = await _listing(db, member.id)

    assert data["proof_library"] == []
    assert data["profile"] == {"positioning": "", "mobility": "", "availability": ""}




async def test_a_member_reads_their_own_guided_profile(db):
    member = make_user(db, "b@example.com")
    prefs = user_prefs.UserPreferences(
        stack_known=["Kafka", "Python"],
        profile_details={
            "positioning": "Ingénieure streaming",
            "mobility": "Lyon",
            "availability": "Tout de suite",
            "experiences": [
                {"role": "Data engineer", "company": "Acme", "start": "2023-01",
                 "highlights": "Pipeline Kafka temps réel, latence divisée par 3"},
                {"role": "Stage", "company": "Beta"},
            ]})
    user_prefs.save(db, member.id, prefs)

    data = await _listing(db, member.id)

    assert data["profile"] == {"positioning": "Ingénieure streaming",
                               "mobility": "Lyon", "availability": "Tout de suite"}
    # Only the experience that says what was done becomes a proof.
    [proof] = data["proof_library"]
    assert proof["titre"] == "Data engineer"
    assert proof["contexte"] == "Acme — 2023-01"
    assert [s.casefold() for s in proof["competences"]] == ["kafka"]


async def test_a_member_interview_sheet_carries_their_proof(db):
    member = make_user(db, "b@example.com")
    user_prefs.save(db, member.id, user_prefs.UserPreferences(
        stack_known=["Kafka"],
        profile_details={"experiences": [
            {"role": "Data engineer", "highlights": "Ingestion Kafka fiabilisée"}]}))
    job = make_job(description="Streaming Kafka")
    db.save(job, filter_reason=None)
    app = app_as(db, member.id)
    add_routes(app, db, profile=PROFILE)
    async with TestClient(TestServer(app)) as client:
        base = f"/board/api/opportunities/job/{job.id}"
        detail = await (await client.get(base)).json()
        sheet = await (await client.get(base + "/preparation.md")).text()

    assert [p["titre"] for p in detail["proofs"]] == ["Data engineer"]
    assert "Ingestion Kafka fiabilisée" in sheet
    # The owner's profile (passed as `profile`) must not leak into a member's sheet.
    assert "Current company" not in sheet and "notice period" not in sheet


# --- bug 6: the receipt adds up, the panel reads the account's row ---------

def _cases():
    yield make_job(title="Senior Data Engineer", location="Paris", tier="A",
                   years_required=6)
    yield make_job(title="Data Engineer", location="Nantes", contract="contractor",
                   tjm_min=500, tjm_max=600, duration_months=12)
    yield make_job(title="Stagiaire data", location="Remote")


@pytest.mark.parametrize("job", list(_cases()))
def test_the_receipt_always_adds_up_to_the_total(job):
    result = ScoreResult(growth=70, passion=40, stack=85, summary="",
                         language_required="en", seniority_fit="over")
    weights = {"growth": 3, "passion": 2, "stack": 3, "money": 2, "housing": 1}
    args = (job, result, 60, 50, weights, {"over": 15}, {"A": 8},
            {"min_months": 6}, {"onsite": 5})

    total, lines = assemble_lines(*args)

    assert total == _assemble(*args)
    assert lines[0][0] == "base"
    assert sum(points for _, points in lines) == total


def test_explain_matches_the_stored_prescore(db):
    member = make_user(db, "b@example.com")
    job = make_job(title="Data Engineer", location="Rennes")
    db.save(job, filter_reason=None)
    sp = load_scoring_prefs(db, member.id)
    score, axes = prescore(job, sp, make_finance())

    receipt = explain(job, sp, make_finance(), axes)

    assert receipt["total"] == score
    assert sum(line["points"] for line in receipt["lines"]) == score


async def test_the_panel_shows_the_reader_refined_risks_and_receipt(db):
    member = make_user(db, "b@example.com")
    job = make_job(title="Data Engineer", risks=["Risque démo"],
                   missing_skills=["Spark"])
    db.save(job, filter_reason=None)
    UserScores(db).upsert(
        member.id, job.id, excluded=None, prescore=60, score=66,
        axes={"growth": 70, "stack": 60, "passion": 50,
              "risks": ["Risque raffiné démo"], "missing_skills": ["Flink"]},
        refined_at="2026-11-07T00:00:00+00:00")
    app = app_as(db, member.id)
    add_routes(app, db, finance=make_finance(), multi_user_scoring=True)
    async with TestClient(TestServer(app)) as client:
        detail = await (await client.get(f"/board/api/jobs/{job.id}")).json()

    assert detail["risks"] == ["Risque raffiné démo"]
    assert detail["missing_skills"] == ["Flink"]
    why = detail["why"]
    assert why["refined"] is True and why["stored"] == 66
    assert sum(line["points"] for line in why["lines"]) == why["total"]


async def test_without_the_flag_the_panel_stays_neutral(db):
    job = make_job(risks=["Risque démo"])
    db.save(job, filter_reason=None)
    app = app_as(db)
    add_routes(app, db)
    async with TestClient(TestServer(app)) as client:
        detail = await (await client.get(f"/board/api/jobs/{job.id}")).json()

    assert detail["risks"] == ["Risque démo"] and detail["why"] is None


# --- bug 7: the Telegram offer opens in the board -------------------------

def test_no_board_button_without_board_url(monkeypatch):
    monkeypatch.delenv("BOARD_URL", raising=False)
    job = make_job()

    assert board_link(job) is None
    assert len(job_keyboard(job).inline_keyboard) == 2


def test_the_board_button_opens_the_offer(monkeypatch):
    monkeypatch.setenv("BOARD_URL", "https://board.example.com/")
    job = make_job()

    rows = job_keyboard(job).inline_keyboard

    assert rows[-1][0].url == f"https://board.example.com/board?job={job.id}"


def test_a_plain_http_board_url_is_refused(monkeypatch):
    monkeypatch.setenv("BOARD_URL", "http://board.example.com")

    assert board_link(make_job()) is None
