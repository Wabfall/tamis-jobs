"""The admin page's monitoring: one state per job board, the career pages
counted per state."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src import source_monitor
from src.database import Database
from src.source_health import SourceHealth
from src.source_rhythm import SourceRhythm
from tests.conftest import make_job

NOW = datetime(2026, 11, 8, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "monitor.db"))


def src(name):
    return SimpleNamespace(name=name)


def ok(name, count=5, at=NOW, blocked=None):
    return {"name": name, "ok": True, "count": count, "error": None,
            "last_ok": at.strftime("%H:%M"), "last_ok_at": at.isoformat(),
            "blocked": blocked or {}}


def by_name(rows):
    return {row["name"]: row for row in rows}






def test_a_failure_keeps_the_date_of_the_last_success(db):
    yesterday = NOW - timedelta(hours=6)
    source_monitor.save_cycle(db, {"wttj": ok("wttj", at=yesterday)},
                              read=["wttj"], now=yesterday)
    # After a restart the in-memory table no longer knows the last success.
    source_monitor.save_cycle(db, {"wttj": {
        "name": "wttj", "ok": False, "count": 0, "error": "HTTP 500",
        "last_ok": None, "last_ok_at": None}}, read=["wttj"], now=NOW)

    row = source_monitor.snapshot(db, [src("wttj")], [("wttj", True)],
                                  now=NOW)["boards"][0]

    assert row["state"] == source_monitor.FAILING
    assert row["error"] == "HTTP 500"
    assert row["last_ok_at"] == yesterday.isoformat()


def test_not_read_last_cycle_is_idle_and_never_read_is_unknown(db):
    source_monitor.save_cycle(db, {"wttj": ok("wttj")}, read=[], now=NOW)

    rows = by_name(source_monitor.snapshot(
        db, [src("wttj"), src("francetravail")],
        [("wttj", True), ("francetravail", True)], now=NOW)["boards"])

    assert rows["wttj"]["state"] == source_monitor.IDLE
    assert rows["francetravail"]["state"] == source_monitor.UNKNOWN


def test_career_pages_are_counted_per_state_worst_first(db):
    tracker = SourceHealth(db)
    for _ in range(3):
        tracker.failure("greenhouse:gone", "HTTP 404 for x", NOW)
    tracker.save()
    rhythm = SourceRhythm(db)
    for _ in range(4):
        rhythm.record("lever:quiet", 0, NOW)
    rhythm.save()
    source_monitor.save_cycle(db, {
        "greenhouse:stripe": ok("greenhouse:stripe"),
        "lever:quiet": ok("lever:quiet"),
        "greenhouse:gone": {"name": "greenhouse:gone", "ok": False, "count": 0,
                            "error": "HTTP 404 for x", "last_ok": None},
    }, read=["greenhouse:stripe", "lever:quiet", "greenhouse:gone"], now=NOW)
    sources = [src("greenhouse:stripe"), src("lever:quiet"), src("greenhouse:gone")]

    pages = source_monitor.snapshot(db, sources, [], now=NOW)["pages"]

    assert pages["total"] == 3
    assert pages["counts"] == {"dead": 1, "slowed": 1, "active": 1}
    assert [r["name"] for r in pages["rows"]] == [
        "greenhouse:gone", "lever:quiet", "greenhouse:stripe"]
    assert pages["rows"][0]["failures"] == 3
    assert pages["rows"][1]["interval_h"] == 12


def test_offers_are_counted_from_the_jobs_table(db):
    db.save(make_job(source="greenhouse", board="stripe",
                     url="https://x/1"), filter_reason=None)
    db.save(make_job(source="jobspy", board="linkedin",
                     url="https://x/2"), filter_reason=None)
    now = datetime.now(timezone.utc)
    source_monitor.save_cycle(db, {}, read=[], now=now)

    data = source_monitor.snapshot(
        db, [src("greenhouse:stripe"), src("jobspy")],
        [("jobspy:linkedin", True), ("jobspy:indeed", True)], now=now)
    rows = by_name(data["boards"] + data["pages"]["rows"])

    assert rows["greenhouse:stripe"]["new_7d"] == 1
    assert rows["jobspy:linkedin"]["seen_24h"] == 1
    assert rows["jobspy:indeed"]["new_7d"] == 0
