import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer

from src import migrations
from src.database import Database
from src.desk.api import add_routes
from src.desk.opportunity_api import WORKSPACE
from src.llm import LLMClient
from src.opportunities import OpportunityWorkspace
from tests.conftest import make_job
from tests.test_llm import FakeOpenRouter
from tests.user_fixtures import app_as, make_user


TODAY = datetime.now(timezone.utc).date().isoformat()
PROFILE = yaml.safe_load((Path(__file__).parents[1] / "config/profile.example.yaml").read_text(encoding="utf-8"))


@pytest.fixture
async def workspace(tmp_path):
    db = Database(str(tmp_path / "workspace.db"))
    job = make_job(description="Python dbt data contracts", salary_min=55000,
                   salary_is_estimated=True, missing_skills=["Airflow"], score=75)
    db.save(job, filter_reason=None)
    db.record_rating(job.id, 5, user_id=1)
    app = app_as(db)
    add_routes(app, db, profile=PROFILE)
    async with TestClient(TestServer(app)) as client:
        yield client, db, job, app[WORKSPACE]




async def test_observations_persist_and_can_return_to_unknown(workspace):
    client, db, job, ws = workspace
    base = f"/board/api/opportunities/job/{job.id}"
    payload = dict(verdict="good", note="Revues en binôme chaque semaine",
                   source="Entretien avec le manager", observed_on=TODAY)
    response = await client.put(base + "/criteria/manager", json=payload)
    assert response.status == 200
    assert len((await response.json())["unknowns"]) == len(ws.detail("job", job.id, user_id=1)["unknowns"])
    # Service reopening on an existing database: idempotent migration.
    from src.opportunities import OpportunityWorkspace
    reopened = OpportunityWorkspace(db, PROFILE)
    item = reopened.detail("job", job.id, user_id=1)["criteria"][0]
    assert item["source"] == payload["source"] and item["verdict"] == "good"
    response = await client.put(base + "/criteria/manager", json={"verdict": "unknown"})
    assert response.status == 200
    assert reopened.detail("job", job.id, user_id=1)["criteria"][0]["verdict"] == "unknown"


@pytest.mark.parametrize("payload", [
    {"verdict": "good"}, {"verdict": True}, {"verdict": []},
    {"verdict": "good", "note": "x", "source": "y", "observed_on": "2999-01-01"},
    {"verdict": "unknown", "note": {}},
    {"verdict": "unknown", "source": "x" * 501},
    {"verdict": "unknown", "observed_on": "2026-9-1"},
    {"verdict": "unknown", "surprise": "value"},
])
async def test_invalid_observations_do_not_write(workspace, payload):
    client, _, job, ws = workspace
    response = await client.put(
        f"/board/api/opportunities/job/{job.id}/criteria/manager", json=payload)
    assert response.status == 400
    assert ws.detail("job", job.id, user_id=1)["criteria"][0]["verdict"] == "unknown"


async def test_outcomes_are_distinct_observations_not_inferred_stages(workspace):
    client, db, job, ws = workspace
    base = f"/board/api/opportunities/job/{job.id}"
    for _ in range(2):
        response = await client.post(base + "/events", json=dict(
            stage="interview", channel="manager", note="Échange technique", occurred_on=TODAY))
        assert response.status == 201
    review = ws.review(user_id=1)
    assert review["channels"] == [{"channel": "manager", "targets": 1, "interview": 1}]
    assert db.get_application_status(job.id, user_id=1) is None  # no invented application status
    event_id = (await response.json())["id"]
    other = make_job(url="https://example.org/other")
    db.save(other, filter_reason=None)
    assert (await client.delete(
        f"/board/api/opportunities/job/{other.id}/events/{event_id}")).status == 404
    assert (await client.delete(base + f"/events/{event_id}")).status == 204
    assert len(ws.detail("job", job.id, user_id=1)["events"]) == 1


@pytest.mark.parametrize("payload", [
    {"stage": "closed", "occurred_on": TODAY},
    {"stage": "offer", "channel": "invented", "occurred_on": TODAY},
    {"stage": [], "occurred_on": TODAY},
    {"stage": "interview", "channel": {}},
    {"stage": "interview"},
    {"stage": "interview", "occurred_on": "2999-01-01"},
])
async def test_invalid_outcomes_are_400(workspace, payload):
    client, _, job, ws = workspace
    response = await client.post(
        f"/board/api/opportunities/job/{job.id}/events", json=payload)
    assert response.status == 400
    assert ws.detail("job", job.id, user_id=1)["events"] == []


async def test_unknown_target_and_malformed_body(workspace):
    client, _, job, _ = workspace
    assert (await client.get("/board/api/opportunities/job/missing")).status == 404
    response = await client.put(
        f"/board/api/opportunities/job/{job.id}/criteria/manager", json=[])
    assert response.status == 400
    assert (await client.put(
        f"/board/api/opportunities/job/{job.id}/criteria/nonsense",
        json={"verdict": "unknown"})).status == 400


async def test_accounts_are_qualified_without_inventing_an_offer(workspace):
    client, db, _, _ = workspace
    account = db.create_outreach_account(
        name="Équipe musique", lane="cdi", segment="music", priority="P0",
        reason="Plateforme Python", city="Angers", user_id=1)
    base = f'/board/api/opportunities/account/{account["id"]}'
    response = await client.get(base)
    assert response.status == 200
    result = await response.json()
    assert result["fit"]["stack"] is None
    assert result["attraction"]["priority"] == "P0"
    assert result["existing"]["actions"] == []


async def test_feedback_reasons_and_comment_reach_scoring_model(workspace):
    _, db, job, _ = workspace
    db.record_rating(job.id, 2, reasons=["site"], comment="Présence trop fréquente pour cette ville", user_id=1)
    liked, disliked = db.get_feedback_examples(with_context=True, user_id=1)
    fake = FakeOpenRouter(['{"growth":50,"stack":80,"passion":0,"summary":"Poste data"}'])
    llm = LLMClient(fake, "score", "application", "Profil")
    await llm.score_job(job, liked, disliked)
    prompt = fake.calls[0]["messages"][0]["content"]
    assert "Présence trop fréquente pour cette ville" in prompt
    assert '"reasons": ["site"]' in prompt
    assert "current\nprofile prevails" in prompt or "current profile prevails" in prompt
    db.clear_feedback(job.id, user_id=1)
    assert db.get_feedback_examples(with_context=True, user_id=1) == ([], [])




async def test_workspace_assets_are_served(workspace):
    client, *_ = workspace
    for url in ("/board/opportunities", "/board/opportunities/"):
        assert (await client.get(url)).status == 200
    script = await client.get("/board/opportunities.js")
    assert script.content_type == "application/javascript"


# --- Isolation (Task 9, migration 2) -----------------------------------------

def _observation(note):
    return dict(verdict="good", note=note, source="entretien", observed_on=TODAY)


def _step(note):
    return dict(stage="interview", channel="manager", note=note, occurred_on=TODAY)


def test_two_users_keep_separate_notes_and_steps(tmp_path):
    db = Database(str(tmp_path / "deux.db"))
    b = make_user(db)
    job = make_job()
    db.save(job, filter_reason=None)
    ws = OpportunityWorkspace(db, PROFILE)
    ws.save_observation("job", job.id, "manager", _observation("note de A"), user_id=1)
    ws.add_event("job", job.id, _step("etape de A"), user_id=1)

    seen_by_b = ws.detail("job", job.id, user_id=b.id)
    assert all(c["verdict"] == "unknown" for c in seen_by_b["criteria"])
    assert seen_by_b["events"] == []
    assert ws.review(user_id=b.id)["channels"] == []

    ws.save_observation("job", job.id, "manager", _observation("note de B"), user_id=b.id)
    assert ws.detail("job", job.id, user_id=1)["criteria"][0]["note"] == "note de A"
    assert ws.detail("job", job.id, user_id=b.id)["criteria"][0]["note"] == "note de B"


def test_b_cannot_delete_a_step_of_a(tmp_path):
    db = Database(str(tmp_path / "deux.db"))
    b = make_user(db)
    job = make_job()
    db.save(job, filter_reason=None)
    ws = OpportunityWorkspace(db, PROFILE)
    event_id = ws.add_event("job", job.id, _step("etape de A"), user_id=1)

    assert ws.delete_event("job", job.id, event_id, user_id=b.id) is False
    assert len(ws.detail("job", job.id, user_id=1)["events"]) == 1


def test_the_migration_gives_existing_notes_and_steps_to_the_owner(tmp_path):
    path = str(tmp_path / "ancienne.db")
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE opportunity_notes (
            kind TEXT NOT NULL, target_id TEXT NOT NULL, criterion TEXT NOT NULL,
            verdict TEXT NOT NULL, note TEXT NOT NULL, source TEXT NOT NULL,
            observed_on TEXT, updated_at TEXT NOT NULL,
            PRIMARY KEY (kind, target_id, criterion))""")
        conn.execute("""CREATE TABLE opportunity_events (
            id INTEGER PRIMARY KEY, kind TEXT NOT NULL, target_id TEXT NOT NULL,
            stage TEXT NOT NULL, channel TEXT NOT NULL, note TEXT NOT NULL,
            occurred_on TEXT NOT NULL, created_at TEXT NOT NULL)""")
        conn.execute("INSERT INTO opportunity_notes VALUES "
                     "('job', 'j1', 'manager', 'good', 'n', 's', '2026-09-01', 'u')")
        conn.execute("INSERT INTO opportunity_events VALUES "
                     "(7, 'job', 'j1', 'interview', 'manager', 'e', '2026-09-01', 'c')")

    db = Database(path)

    with db._conn() as conn:
        note = conn.execute("SELECT * FROM opportunity_notes").fetchone()
        event = conn.execute("SELECT * FROM opportunity_events").fetchone()
        pk = [r["name"] for r in sorted(
            (r for r in conn.execute("PRAGMA table_info(opportunity_notes)") if r["pk"]),
            key=lambda r: r["pk"])]
    assert note["user_id"] == 1 and note["note"] == "n"
    assert event["user_id"] == 1 and event["id"] == 7
    assert pk == ["user_id", "kind", "target_id", "criterion"]


def test_the_migration_loses_no_row_and_no_column(tmp_path):
    """Required proof: every row, with all its columns, not only the id. Two
    rows per table, one with a NULL observed_on, so as not to settle for a
    single happy case."""
    path = str(tmp_path / "deux_lignes.db")
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE opportunity_notes (
            kind TEXT NOT NULL, target_id TEXT NOT NULL, criterion TEXT NOT NULL,
            verdict TEXT NOT NULL, note TEXT NOT NULL, source TEXT NOT NULL,
            observed_on TEXT, updated_at TEXT NOT NULL,
            PRIMARY KEY (kind, target_id, criterion))""")
        conn.execute("""CREATE TABLE opportunity_events (
            id INTEGER PRIMARY KEY, kind TEXT NOT NULL, target_id TEXT NOT NULL,
            stage TEXT NOT NULL, channel TEXT NOT NULL, note TEXT NOT NULL,
            occurred_on TEXT NOT NULL, created_at TEXT NOT NULL)""")
        conn.execute("INSERT INTO opportunity_notes VALUES "
                     "('job', 'j1', 'manager', 'good', 'n1', 's1', '2026-09-01', 'u1')")
        conn.execute("INSERT INTO opportunity_notes VALUES "
                     "('account', '3', 'team', 'concern', 'n2', 's2', NULL, 'u2')")
        conn.execute("INSERT INTO opportunity_events VALUES "
                     "(7, 'job', 'j1', 'interview', 'manager', 'e1', '2026-09-01', 'c1')")
        conn.execute("INSERT INTO opportunity_events VALUES "
                     "(9, 'account', '3', 'contact', 'unknown', 'e2', '2026-09-02', 'c2')")

    db = Database(path)

    with db._conn() as conn:
        notes = {(r["kind"], r["target_id"], r["criterion"]): dict(r)
                 for r in conn.execute("SELECT * FROM opportunity_notes")}
        events = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM opportunity_events")}

    assert len(notes) == 2 and len(events) == 2
    assert notes[("job", "j1", "manager")] == dict(
        user_id=1, kind="job", target_id="j1", criterion="manager", verdict="good",
        note="n1", source="s1", observed_on="2026-09-01", updated_at="u1")
    assert notes[("account", "3", "team")] == dict(
        user_id=1, kind="account", target_id="3", criterion="team", verdict="concern",
        note="n2", source="s2", observed_on=None, updated_at="u2")
    assert events[7] == dict(
        id=7, user_id=1, kind="job", target_id="j1", stage="interview",
        channel="manager", note="e1", occurred_on="2026-09-01", created_at="c1")
    assert events[9] == dict(
        id=9, user_id=1, kind="account", target_id="3", stage="contact",
        channel="unknown", note="e2", occurred_on="2026-09-02", created_at="c2")


def test_the_migration_rebuilds_the_index_and_the_foreign_keys(tmp_path):
    """Required proof: a forgotten index does not show in tests and costs
    dearly in production. We check the explicit index on opportunity_events and
    the foreign key to users on both tables."""
    path = str(tmp_path / "index.db")
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE opportunity_notes (
            kind TEXT NOT NULL, target_id TEXT NOT NULL, criterion TEXT NOT NULL,
            verdict TEXT NOT NULL, note TEXT NOT NULL, source TEXT NOT NULL,
            observed_on TEXT, updated_at TEXT NOT NULL,
            PRIMARY KEY (kind, target_id, criterion))""")
        conn.execute("""CREATE TABLE opportunity_events (
            id INTEGER PRIMARY KEY, kind TEXT NOT NULL, target_id TEXT NOT NULL,
            stage TEXT NOT NULL, channel TEXT NOT NULL, note TEXT NOT NULL,
            occurred_on TEXT NOT NULL, created_at TEXT NOT NULL)""")

    db = Database(path)

    with db._conn() as conn:
        event_indexes = {r["name"] for r in
                         conn.execute("PRAGMA index_list(opportunity_events)")}
        event_fk = [dict(r) for r in
                    conn.execute("PRAGMA foreign_key_list(opportunity_events)")]
        note_fk = [dict(r) for r in
                  conn.execute("PRAGMA foreign_key_list(opportunity_notes)")]

    assert "opportunity_events_target" in event_indexes
    assert any(fk["table"] == "users" and fk["from"] == "user_id" for fk in event_fk)
    assert any(fk["table"] == "users" and fk["from"] == "user_id" for fk in note_fk)

    # Uniqueness constraint per user, not global: two accounts can each rate
    # the same criterion of the same target without stepping on each other (the
    # trap documented for outreach_contacts, carried over here).
    b = make_user(db)
    ws = OpportunityWorkspace(db, PROFILE)
    job = make_job()
    db.save(job, filter_reason=None)
    ws.save_observation("job", job.id, "manager", _observation("note de A"), user_id=1)
    ws.save_observation("job", job.id, "manager", _observation("note de B"), user_id=b.id)
    with db._conn() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM opportunity_notes WHERE kind='job' AND target_id=?",
            (job.id,)).fetchone()[0]
    assert count == 2


def test_migration_2_is_atomic_if_it_fails_partway(tmp_path, monkeypatch):
    """Required proof: a failure in the middle of the migration must leave
    nothing half done, not even the table already recreated before the failure."""
    path = str(tmp_path / "panne.db")
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE opportunity_notes (
        kind TEXT NOT NULL, target_id TEXT NOT NULL, criterion TEXT NOT NULL,
        verdict TEXT NOT NULL, note TEXT NOT NULL, source TEXT NOT NULL,
        observed_on TEXT, updated_at TEXT NOT NULL,
        PRIMARY KEY (kind, target_id, criterion))""")
    conn.execute("""CREATE TABLE opportunity_events (
        id INTEGER PRIMARY KEY, kind TEXT NOT NULL, target_id TEXT NOT NULL,
        stage TEXT NOT NULL, channel TEXT NOT NULL, note TEXT NOT NULL,
        occurred_on TEXT NOT NULL, created_at TEXT NOT NULL)""")
    conn.execute("INSERT INTO opportunity_notes VALUES "
                 "('job', 'j1', 'manager', 'good', 'n', 's', '2026-09-01', 'u')")
    conn.commit()

    all_migrations = list(migrations.MIGRATIONS)
    monkeypatch.setattr(migrations, "MIGRATIONS",
                        [m for m in all_migrations if m[0] == 1])
    migrations.apply_migrations(conn)   # sets account #1 alone

    real_rebuild = migrations._rebuild

    def flaky_rebuild(c, table, *args, **kwargs):
        if table == "opportunity_events":
            raise RuntimeError("panne au milieu de la migration 2")
        return real_rebuild(c, table, *args, **kwargs)

    monkeypatch.setattr(migrations, "_rebuild", flaky_rebuild)
    monkeypatch.setattr(migrations, "MIGRATIONS", all_migrations)

    with pytest.raises(RuntimeError):
        migrations.apply_migrations(conn)

    cols = [r[1] for r in conn.execute("PRAGMA table_info(opportunity_notes)")]
    row = conn.execute("SELECT * FROM opportunity_notes").fetchone()
    assert "user_id" not in cols  # the recreation already done was undone too
    assert row == ("job", "j1", "manager", "good", "n", "s", "2026-09-01", "u")
    assert migrations.applied_numbers(conn) == {1}
    conn.close()
