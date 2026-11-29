"""The jobs.db snapshots: consistent, compressed, pruned, and taken before
every deployment."""
import gzip
import sqlite3
from datetime import datetime, timedelta, timezone

from src import backup
from src.database import Database
from src.scheduler import build_scheduler
from tests.conftest import make_job

NOW = datetime(2026, 11, 7, 3, 30, tzinfo=timezone.utc)


def _restore(snapshot, tmp_path):
    restored = tmp_path / "restored.db"
    restored.write_bytes(gzip.decompress(snapshot.read_bytes()))
    return Database(str(restored))


def test_a_snapshot_restores_the_whole_base(tmp_path):
    db = Database(str(tmp_path / "jobs.db"))
    job = make_job()
    db.save(job, filter_reason=None)

    snap = backup.snapshot(tmp_path / "jobs.db", tmp_path / "backups",
                           label="daily", now=NOW)

    assert snap.name == "jobs-daily-20261107T033000Z.db.gz"
    assert _restore(snap, tmp_path).get_by_id(job.id).title == job.title


def test_a_snapshot_is_consistent_while_a_connection_holds_a_write(tmp_path):
    Database(str(tmp_path / "jobs.db"))
    writer = sqlite3.connect(tmp_path / "jobs.db")
    writer.execute("CREATE TABLE t (x)")
    writer.execute("INSERT INTO t VALUES (1)")
    writer.commit()
    writer.execute("INSERT INTO t VALUES (2)")  # not committed

    snap = backup.snapshot(tmp_path / "jobs.db", tmp_path / "backups", now=NOW)
    writer.rollback()
    writer.close()

    copy = tmp_path / "copy.db"
    copy.write_bytes(gzip.decompress(snap.read_bytes()))
    assert sqlite3.connect(copy).execute("SELECT x FROM t").fetchall() == [(1,)]


def test_no_base_yet_is_not_an_error(tmp_path):
    assert backup.snapshot(tmp_path / "absent.db", tmp_path / "b") is None


def test_old_snapshots_go_but_the_last_ones_stay(tmp_path):
    dest = tmp_path / "backups"
    dest.mkdir()
    for days in (1, 20, 30, 40, 50):
        stamp = NOW - timedelta(days=days)
        (dest / f"jobs-daily-{stamp:%Y%m%dT%H%M%SZ}.db.gz").write_bytes(b"x")
    (dest / "jobs-pre-deploy-20200101T000000Z.db.gz").write_bytes(b"x")
    (dest / "notes.txt").write_bytes(b"x")

    backup.prune(dest, label="daily", now=NOW)

    left = sorted(p.name for p in dest.iterdir())
    # 1, 20 and 30 days: the three most recent, kept whatever their age.
    assert len([n for n in left if n.startswith("jobs-daily-")]) == 3
    assert "jobs-pre-deploy-20200101T000000Z.db.gz" in left
    assert "notes.txt" in left


def test_the_daily_backup_is_scheduled_at_night_in_madrid_time():
    async def _noop():
        return None

    job = build_scheduler(_noop, _noop, _noop, backup_fn=_noop).get_job("db_backup")

    assert job is not None
    assert "Madrid" in str(job.trigger.timezone)
    assert "hour='3'" in str(job.trigger)


