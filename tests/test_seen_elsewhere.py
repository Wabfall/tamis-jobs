"""The same opening on several boards: kept once, the others remembered so the
board can say "seen on 3 sites" and when it was put back online."""
from datetime import datetime, timedelta, timezone

import pytest

from src.database import Database
from src.dedup import deduplicate, split_duplicates
from tests.conftest import make_job


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "seen.db"))


def _twins():
    canonical = make_job(source="greenhouse", url="https://gh/1",
                         title="Senior Data Engineer", company="Algolia", location="Paris, France")
    board = make_job(source="jobspy", url="https://linkedin/1",
                     title="Senior Data Engineer (F/H)", company="Algolia SAS", location="Paris")
    return canonical, board


def test_split_keeps_the_canonical_source_and_returns_the_others():
    canonical, board = _twins()
    other = make_job(title="Machine Learning Engineer", url="https://gh/2")
    kept, others = split_duplicates([board, canonical, other])
    assert {j.url for j in kept} == {"https://gh/1", "https://gh/2"}
    assert [j.url for j in others] == ["https://linkedin/1"]
    assert deduplicate([board, canonical, other]) == kept


def test_seen_elsewhere_lists_the_other_boards(db):
    canonical, board = _twins()
    db.save(canonical, filter_reason=None)
    db.save(board, filter_reason=f"duplicate:{canonical.id}")
    seen = db.seen_elsewhere([canonical.id, "unknown"])
    assert seen == {canonical.id: {"sources": ["jobspy"], "reposted_at": None}}


def test_a_twin_two_weeks_later_is_a_repost(db):
    canonical, board = _twins()
    db.save(canonical, filter_reason=None)
    later = make_job(source="wttj", url="https://wttj/1", title="Senior Data Engineer",
                     company="Algolia", location="Paris")
    later.first_seen = datetime.now(timezone.utc) + timedelta(days=20)
    later.last_seen = later.first_seen
    db.save(later, filter_reason=f"duplicate:{canonical.id}")
    entry = db.seen_elsewhere([canonical.id])[canonical.id]
    assert entry["sources"] == ["wttj"]
    assert entry["reposted_at"] == later.first_seen.isoformat()


def test_no_twin_no_entry(db):
    canonical, _ = _twins()
    db.save(canonical, filter_reason=None)
    assert db.seen_elsewhere([canonical.id]) == {}
    assert db.seen_elsewhere([]) == {}
