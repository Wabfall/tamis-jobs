"""Snapshots of jobs.db.

The base holds everything — accounts, password hashes, votes, applications,
interview notes, contacts — and the migrations rewrite it at every start.
Nothing saved it: a bad migration or a lost disk lost it all.

A snapshot goes through SQLite's backup API, which gives a consistent copy
even while the bot writes (a plain `cp` of a live base can tear a page). It
is gzipped: the base is mostly ad descriptions, which compress well, and a
small file is what an off-VPS copy wants.

    python -m src.backup --label pre-deploy

Restore: stop the container, `gunzip -c <snapshot> > data/jobs.db`, start.
"""
import argparse
import gzip
import logging
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

DB_PATH = Path("data/jobs.db")
BACKUP_DIR = Path("data/backups")
KEEP_DAYS = 14
# Whatever their age, the last few of each label are kept: a bot stopped for
# three weeks must not wake up to an empty backup folder.
KEEP_AT_LEAST = 3


def snapshot(db_path: Path = DB_PATH, dest_dir: Path = BACKUP_DIR, *,
             label: str = "daily", now: datetime | None = None,
             keep_days: int = KEEP_DAYS) -> Path | None:
    """Writes `<dest_dir>/jobs-<label>-<UTC stamp>.db.gz`, prunes the old
    ones of the same label, and returns the new file. None when there is no
    base yet (first deployment)."""
    db_path, dest_dir = Path(db_path), Path(dest_dir)
    if not db_path.exists():
        logger.warning("no base at %s: nothing to back up", db_path)
        return None
    now = now or datetime.now(timezone.utc)
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"jobs-{label}-{now:%Y%m%dT%H%M%SZ}.db.gz"
    with tempfile.TemporaryDirectory(dir=dest_dir) as scratch:
        raw = Path(scratch) / "jobs.db"
        source = sqlite3.connect(db_path)
        try:
            copy = sqlite3.connect(raw)
            try:
                source.backup(copy)
            finally:
                copy.close()
        finally:
            source.close()
        check = sqlite3.connect(raw)
        try:
            verdict = check.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            check.close()
        if verdict != "ok":
            raise RuntimeError(f"snapshot failed its integrity check: {verdict}")
        partial = target.with_suffix(".gz.part")
        with open(raw, "rb") as plain, gzip.open(partial, "wb") as packed:
            shutil.copyfileobj(plain, packed)
        # Renamed only once complete: a half-written file never looks like a
        # snapshot to the pruning or to the off-VPS copy.
        partial.rename(target)
    prune(dest_dir, label=label, now=now, keep_days=keep_days)
    logger.info("base backed up to %s (%.1f MB)", target,
                target.stat().st_size / 1e6)
    return target


def prune(dest_dir: Path, *, label: str, now: datetime,
          keep_days: int = KEEP_DAYS) -> list[Path]:
    """Deletes the snapshots of `label` older than `keep_days`, except the
    `KEEP_AT_LEAST` most recent. Returns what was deleted."""
    found = sorted(Path(dest_dir).glob(f"jobs-{label}-*.db.gz"), reverse=True)
    horizon = now - timedelta(days=keep_days)
    gone = []
    for path in found[KEEP_AT_LEAST:]:
        stamp = path.name[len(f"jobs-{label}-"):-len(".db.gz")]
        try:
            taken = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(
                tzinfo=timezone.utc)
        except ValueError:
            continue  # not ours: left alone
        if taken < horizon:
            path.unlink()
            gone.append(path)
    return gone


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--label", default="manual")
    parser.add_argument("--db", default=str(DB_PATH))
    parser.add_argument("--dest", default=str(BACKUP_DIR))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    snapshot(Path(args.db), Path(args.dest), label=args.label)
    return 0


if __name__ == "__main__":
    sys.exit(main())
