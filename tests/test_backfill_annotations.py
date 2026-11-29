"""The backfill re-scores the open stock, once, and can resume."""
from src.backfill import postings_to_annotate
from tests.conftest import make_job


def _open_job(db, url, **kwargs):
    job = make_job(url=url, **kwargs)
    job.score = 60
    job.score_growth = 70
    job.score_stack = 70
    job.score_passion = 0
    db.save(job, filter_reason=None)
    return job


def test_only_unannotated_postings_are_selected(tmp_path):
    """The backfill must be restartable without paying for everything again.

    It makes ~1,728 model calls. An interruption at the 1,500th must not force
    starting the first 1,500 over.
    """
    from src.database import Database
    db = Database(str(tmp_path / "jobs.db"))

    _open_job(db, "https://example.com/a-faire")
    done = _open_job(db, "https://example.com/deja-fait")
    done.role_family = "data_eng"
    db.update_annotations(done)

    remaining = postings_to_annotate(db)

    assert [j.url for j in remaining] == ["https://example.com/a-faire"]


def test_a_rule_rejected_posting_is_left_alone(tmp_path):
    """We do not pay the model for jobs the filter already discarded."""
    from src.database import Database
    db = Database(str(tmp_path / "jobs.db"))

    _open_job(db, "https://example.com/retenue")
    rejected = make_job(url="https://example.com/rejetee")
    db.save(rejected, filter_reason="title_excluded")

    remaining = postings_to_annotate(db)

    assert [j.url for j in remaining] == ["https://example.com/retenue"]
