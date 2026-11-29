"""The `q=` query is the batch's real safeguard.

The `gmail.readonly` scope technically gives access to the whole mailbox; what
bounds what goes through the container is this string. A query that is too
broad would bring into `jobs.db` emails that have no business there.
"""
from datetime import datetime, timezone

import pytest

from src.database import Database
from src.mail.query import build_query
from tests.conftest import make_job

SINCE = datetime(2026, 9, 18, 12, tzinfo=timezone.utc)
SENDERS = ["welcometothejungle.com", "free-work.com"]


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "query.db"))


def _applied(db, company: str, status: str = "sent", url: str = ""):
    job = make_job(company=company, url=url or f"https://o/{company}")
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, status, user_id=1)
    return job


def test_the_query_names_the_open_applications(db):
    _applied(db, "Qonto")
    _applied(db, "Doctolib")

    q = build_query(db, SENDERS, SINCE, user_id=1)

    assert '"Qonto"' in q
    assert '"Doctolib"' in q


def test_the_query_names_the_platform_senders(db):
    _applied(db, "Qonto")

    q = build_query(db, SENDERS, SINCE, user_id=1)

    assert "from:welcometothejungle.com" in q
    assert "from:free-work.com" in q


def test_a_rejected_application_leaves_the_query(db):
    """Its story is over: naming it would bring in emails that can no longer
    change anything."""
    _applied(db, "Qonto", status="rejected")
    _applied(db, "Doctolib")

    q = build_query(db, SENDERS, SINCE, user_id=1)

    assert "Qonto" not in q
    assert '"Doctolib"' in q


def test_the_query_carries_the_incremental_window(db):
    _applied(db, "Qonto")

    q = build_query(db, SENDERS, SINCE, user_id=1)

    assert f"after:{int(SINCE.timestamp())}" in q


def test_the_same_employer_is_named_once(db):
    _applied(db, "Qonto", url="https://o/1")
    _applied(db, "qonto", url="https://o/2")

    assert build_query(db, SENDERS, SINCE, user_id=1).count("onto") == 1


def test_the_query_is_capped(db):
    """Gmail truncates or refuses a query that is too long, and does not say
    which of the companies is the problem: it returns zero results."""
    for index in range(10):
        _applied(db, f"Boite{index}", url=f"https://o/{index}")

    q = build_query(db, SENDERS, SINCE, max_companies=3, user_id=1)

    assert sum(q.count(f'"Boite{i}"') for i in range(10)) == 3


def test_a_quote_in_a_name_cannot_break_the_query(db):
    """A double quote would break the whole query, silently."""
    _applied(db, 'La "Bonne" Boite')

    q = build_query(db, SENDERS, SINCE, user_id=1)

    assert q.count('"') % 2 == 0
    assert '"La  Bonne  Boite"' in q


def test_a_name_reduced_to_nothing_by_cleanup_is_skipped(db):
    """A name that does not survive quote removal must not insert an empty term
    into the OR: that would be a "" indistinguishable from zero results, or
    worse, a term that matches everything."""
    _applied(db, '"')
    _applied(db, "Doctolib")

    q = build_query(db, SENDERS, SINCE, user_id=1)

    assert '""' not in q
    assert '"Doctolib"' in q


def test_a_naive_since_is_treated_as_utc(db):
    """`datetime.timestamp()` on a naive datetime uses the machine's local time
    zone: without this assumption, `after:` would skip or re-sweep a slice of
    the mailbox depending on the host, silently."""
    _applied(db, "Qonto")

    naive = datetime(2026, 9, 18, 12)
    aware = datetime(2026, 9, 18, 12, tzinfo=timezone.utc)

    assert build_query(db, SENDERS, naive, user_id=1) == build_query(db, SENDERS, aware, user_id=1)


def test_nothing_to_look_for_is_an_empty_query(db):
    """A fresh install, with no application or sender: the query is empty, and
    the cycle must above all not go and search the whole mailbox."""
    assert build_query(db, [], SINCE, user_id=1) == ""
