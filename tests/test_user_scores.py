"""The per-user score table, and its repository."""
import sqlite3

import pytest

from src.database import Database
from src.users import UserRepository
from tests.conftest import make_job
from tests.user_fixtures import make_user


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "scores.db"))


def _user(db, email):
    # `tests/user_fixtures.py` comes from batch 1; `tests/scoring_fixtures.py`,
    # imported further down from task 12 on, is created in task 8.
    return make_user(db, email, email.split("@")[0])


def _insert(db, user_id, job_id, score=50):
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO user_job_scores (user_id, job_id, prescore, score) "
            "VALUES (?,?,?,?)", (user_id, job_id, score, score),
        )


def _count(db):
    with db._conn() as conn:
        return conn.execute("SELECT COUNT(*) FROM user_job_scores").fetchone()[0]


def test_migration_30_creates_the_table(db):
    with db._conn() as conn:
        columns = {r[1] for r in conn.execute(
            "PRAGMA table_info(user_job_scores)")}

    assert columns == {"user_id", "job_id", "excluded", "prescore", "score",
                        "axes", "refined_at", "notified_at"}


def test_one_row_per_user_and_posting(db):
    user = _user(db, "a@example.com")
    job = make_job()
    db.save(job, filter_reason=None)
    _insert(db, user.id, job.id)

    with pytest.raises(sqlite3.IntegrityError):
        _insert(db, user.id, job.id)


def test_forgetting_a_posting_drops_its_scores(db):
    """`forget` deletes a failed job so that it is retried: its scores must not
    outlive it as orphans."""
    user = _user(db, "a@example.com")
    job = make_job()
    db.save(job, filter_reason=None)
    _insert(db, user.id, job.id)

    db.forget(job.id)

    assert _count(db) == 0


def test_deleting_a_user_drops_their_scores(db):
    user = _user(db, "a@example.com")
    job = make_job()
    db.save(job, filter_reason=None)
    _insert(db, user.id, job.id)

    UserRepository(db).delete(user.id)

    assert _count(db) == 0


from datetime import datetime, timedelta, timezone

from src.personal_scoring import UserScores


def _saved(db, url, **values):
    job = make_job(url=url)
    for name, value in values.items():
        setattr(job, name, value)
    db.save(job, filter_reason=None)
    return job


def test_upsert_then_rows(db):
    user = _user(db, "a@example.com")
    job = _saved(db, "https://example.com/1")
    scores = UserScores(db)

    scores.upsert(user.id, job.id, excluded=None, prescore=60, score=60,
                  axes={"growth": 70}, refined_at=None)
    scores.upsert(user.id, job.id, excluded=None, prescore=61, score=75,
                  axes={"growth": 90}, refined_at="2026-09-21T10:00:00+00:00")

    row = scores.rows(user.id)[job.id]
    assert (row["prescore"], row["score"]) == (61, 75)
    assert row["axes"] == {"growth": 90}
    assert row["refined_at"] == "2026-09-21T10:00:00+00:00"


def test_an_update_never_resets_notified_at(db):
    """Recomputing stage 2 must not resend an alert already sent."""
    user = _user(db, "a@example.com")
    job = _saved(db, "https://example.com/1")
    scores = UserScores(db)
    scores.upsert(user.id, job.id, excluded=None, prescore=80, score=80,
                  axes={}, refined_at=None)
    scores.mark_notified(user.id, [job.id])

    scores.upsert(user.id, job.id, excluded=None, prescore=81, score=81,
                  axes={}, refined_at=None, notified_at=None)

    assert scores.rows(user.id)[job.id]["notified_at"] is not None


def test_the_excluded_column_survives_the_upsert_keyword_clash(db):
    """`excluded` is also the name of SQLite's UPSERT pseudo-table."""
    user = _user(db, "a@example.com")
    job = _saved(db, "https://example.com/1")
    scores = UserScores(db)
    scores.upsert(user.id, job.id, excluded=None, prescore=50, score=50,
                  axes={}, refined_at=None)

    scores.upsert(user.id, job.id, excluded="famille:ops", prescore=None,
                  score=None, axes={}, refined_at=None)

    assert scores.rows(user.id)[job.id]["excluded"] == "famille:ops"


def test_top_gives_this_user_s_best_open_postings(db):
    a, b = _user(db, "a@example.com"), _user(db, "b@example.com")
    high = _saved(db, "https://example.com/haut", title="Haut")
    low = _saved(db, "https://example.com/bas", title="Bas")
    excluded_job = _saved(db, "https://example.com/exclue")
    vanished = _saved(db, "https://example.com/disparue",
                      last_seen=datetime.now(timezone.utc) - timedelta(days=5))
    scores = UserScores(db)
    for job, score in ((high, 80), (low, 40), (vanished, 99)):
        scores.upsert(a.id, job.id, excluded=None, prescore=score, score=score,
                      axes={"growth": score}, refined_at=None)
    scores.upsert(a.id, excluded_job.id, excluded="famille:ops", prescore=None,
                  score=None, axes=None, refined_at=None)
    scores.upsert(b.id, low.id, excluded=None, prescore=95, score=95,
                  axes={}, refined_at=None)

    top = scores.top(a.id, limit=10)

    assert [job.title for job, _ in top] == ["Haut", "Bas"]
    # The score carried by the returned job is A's, not B's.
    assert [job.score for job, _ in top] == [80, 40]
    assert top[0][0].score_growth == 80
    assert [j.title for j, _ in scores.top(a.id, limit=10, min_score=50)] == ["Haut"]


def test_pending_alerts_skip_the_notified_and_the_low(db):
    user = _user(db, "a@example.com")
    high = _saved(db, "https://example.com/haut")
    already = _saved(db, "https://example.com/deja")
    low = _saved(db, "https://example.com/bas")
    scores = UserScores(db)
    for job, score in ((high, 80), (already, 90), (low, 30)):
        scores.upsert(user.id, job.id, excluded=None, prescore=score,
                      score=score, axes={}, refined_at=None)
    scores.mark_notified(user.id, [already.id])

    assert [j.id for j, _ in scores.pending_alerts(user.id, 74)] == [high.id]


def test_pending_alerts_skip_what_this_account_already_judged(db):
    """The digest no longer offers again an offer rated "no" or applied to;
    another account's judgement does not count."""
    user = _user(db, "a@example.com")
    other = _user(db, "b@example.com")
    kept = _saved(db, "https://example.com/garde")
    rated_down = _saved(db, "https://example.com/hors-sujet")
    thumbed_down = _saved(db, "https://example.com/pouce")
    applied = _saved(db, "https://example.com/postule")
    judged_elsewhere = _saved(db, "https://example.com/ailleurs")
    rated_meh = _saved(db, "https://example.com/bof")
    scores = UserScores(db)
    for job in (kept, rated_down, thumbed_down, applied, judged_elsewhere,
                rated_meh):
        scores.upsert(user.id, job.id, excluded=None, prescore=80, score=80,
                      axes={}, refined_at=None)
    db.record_rating(rated_down.id, 1, ["hors sujet"], user_id=user.id)
    db.record_feedback(thumbed_down.id, "down", user_id=user.id)
    db.record_application(applied.id, "lettre.md", user_id=user.id)
    db.record_rating(judged_elsewhere.id, 1, user_id=other.id)
    db.record_rating(rated_meh.id, 3, user_id=user.id)

    pending = {j.id for j, _ in scores.pending_alerts(user.id, 74)}

    assert pending == {kept.id, judged_elsewhere.id, rated_meh.id}


def test_the_dicts_have_the_shape_the_contract_fixes(db):
    """Contract amendment, point 11: score, prescore, decoded axes, refined."""
    user = _user(db, "a@example.com")
    job = _saved(db, "https://example.com/haut")
    UserScores(db).upsert(user.id, job.id, excluded=None, prescore=70, score=82,
                          axes={"growth": 90}, refined_at="2026-09-21T10:00:00+00:00")

    (_, info), = UserScores(db).top(user.id, limit=1)

    assert (info["score"], info["prescore"]) == (82, 70)
    assert info["axes"] == {"growth": 90}
    assert info["refined"] is True


def test_the_mirror_copies_the_score_and_fills_only_empty_axes(db):
    """The mirror feeds the owner's digest and /top until batch 5.

    It does not overwrite the old prompt's axes: that is what allows going back
    with a simple /rescore.
    """
    user = _user(db, "a@example.com")
    old_one = _saved(db, "https://example.com/ancienne", score=50,
                      score_growth=33)
    new_one = _saved(db, "https://example.com/nouvelle")
    excluded_job = _saved(db, "https://example.com/exclue", score=70)
    scores = UserScores(db)
    scores.upsert(user.id, old_one.id, excluded=None, prescore=72, score=72,
                  axes={"growth": 80, "stack": 70, "passion": 0}, refined_at=None)
    scores.upsert(user.id, new_one.id, excluded=None, prescore=64, score=64,
                  axes={"growth": 60, "stack": 65, "passion": 80,
                        "seniority_fit": "match"}, refined_at=None)
    scores.upsert(user.id, excluded_job.id, excluded="zone:idf", prescore=None,
                  score=None, axes=None, refined_at=None)

    assert scores.mirror_to_jobs(user.id) == 3

    reread_one = db.get_by_id(old_one.id)
    assert (reread_one.score, reread_one.score_growth) == (72, 33)
    fresh = db.get_by_id(new_one.id)
    assert (fresh.score, fresh.score_growth, fresh.score_passion) == (64, 60, 80)
    assert db.get_by_id(excluded_job.id).score is None


def test_the_mirror_can_be_limited_to_some_postings(db):
    user = _user(db, "a@example.com")
    one = _saved(db, "https://example.com/une", score=10)
    other = _saved(db, "https://example.com/autre", score=10)
    scores = UserScores(db)
    for job in (one, other):
        scores.upsert(user.id, job.id, excluded=None, prescore=60, score=60,
                      axes={}, refined_at=None)

    scores.mirror_to_jobs(user.id, [one.id])

    assert db.get_by_id(one.id).score == 60
    assert db.get_by_id(other.id).score == 10


from src import personal_scoring
from src.personal_scoring import on_preferences_saved, rescore_user
from tests.scoring_fixtures import make_finance, make_sp, owner


def _stock(db):
    data = _saved(db, "https://example.com/data", role_family="data_eng",
                  technologies=["Python", "dbt", "Airflow"], sectors=["musique"])
    ops = _saved(db, "https://example.com/ops", role_family="ops",
                 technologies=["Kubernetes"], sectors=[])
    return data, ops


def _prefs(monkeypatch, sp_by_user):
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda db, user_id: sp_by_user[user_id])


def test_rescore_user_scores_the_whole_open_stock(db, monkeypatch):
    user = _user(db, "a@example.com")
    data, ops = _stock(db)
    _prefs(monkeypatch, {user.id: make_sp(excluded_role_families=["ops"])})

    assert rescore_user(db, user.id, make_finance()) == 2

    lines = UserScores(db).rows(user.id)
    assert lines[data.id]["score"] == 81 and lines[data.id]["prescore"] == 81
    assert lines[ops.id]["excluded"] == "famille:ops"
    assert lines[ops.id]["score"] is None


def test_the_stock_is_not_news(db, monkeypatch):
    """Joining the tool must not trigger 1,700 alerts: rows created on the
    stock are born already notified."""
    user = _user(db, "a@example.com")
    data, _ = _stock(db)
    _prefs(monkeypatch, {user.id: make_sp()})

    rescore_user(db, user.id, make_finance())

    assert UserScores(db).rows(user.id)[data.id]["notified_at"] is not None


def test_a_refined_posting_keeps_its_llm_axes_under_new_criteria(db, monkeypatch):
    user = _user(db, "a@example.com")
    data, _ = _stock(db)
    UserScores(db).upsert(
        user.id, data.id, excluded=None, prescore=81, score=77,
        axes={"growth": 90, "stack": 60, "passion": 80, "money": None,
              "housing": None, "seniority_fit": "match"},
        refined_at="2026-09-21T10:00:00+00:00")
    _prefs(monkeypatch, {user.id: make_sp(
        weights={"growth": 1, "stack": 0, "passion": 0})})

    rescore_user(db, user.id, make_finance())

    row = UserScores(db).rows(user.id)[data.id]
    assert row["score"] == 90
    assert row["refined_at"] == "2026-09-21T10:00:00+00:00"
    assert row["axes"]["growth"] == 90


def test_an_excluded_row_keeps_its_paid_axes(db, monkeypatch):
    """Excluding then re-accepting a family must not pay for refinement again."""
    user = _user(db, "a@example.com")
    data, _ = _stock(db)
    axes = {"growth": 90, "stack": 60, "passion": 80, "seniority_fit": "match"}
    UserScores(db).upsert(user.id, data.id, excluded=None, prescore=81,
                          score=77, axes=axes, refined_at="2026-09-21T10:00:00+00:00")
    _prefs(monkeypatch, {user.id: make_sp(excluded_role_families=["data_eng"])})

    rescore_user(db, user.id, make_finance())

    row = UserScores(db).rows(user.id)[data.id]
    assert row["excluded"] == "famille:data_eng"
    assert row["axes"]["growth"] == 90
    assert row["refined_at"] is not None


def test_saving_the_owner_s_form_refreshes_the_mirror(db, monkeypatch):
    me = owner(db)
    data, _ = _stock(db)
    _prefs(monkeypatch, {me.id: make_sp()})

    on_preferences_saved(db, me.id, finance=make_finance())

    assert db.get_by_id(data.id).score == 81


def test_saving_another_user_s_form_leaves_jobs_score_alone(db, monkeypatch):
    owner(db)
    other = _user(db, "b@example.com")
    data, _ = _stock(db)
    _prefs(monkeypatch, {other.id: make_sp()})

    on_preferences_saved(db, other.id, finance=make_finance())

    assert db.get_by_id(data.id).score is None
    assert UserScores(db).rows(other.id)[data.id]["score"] == 81


def test_saving_a_form_leaves_the_gate_rejections_alone(db, monkeypatch):
    """The forgetting belongs to the cycle (`reopen_gate_if_wishes_changed`):
    done from the form's thread, a running cycle would freeze them again."""
    other = _user(db, "b@example.com")
    refused = make_job(url="https://example.com/product-manager")
    db.save(refused, filter_reason="gate:metier")
    _prefs(monkeypatch, {other.id: make_sp()})

    on_preferences_saved(db, other.id, finance=make_finance())

    assert db.exists(refused.id)


def _reopen(db):
    from src.personal_scoring import reopen_gate_if_wishes_changed
    return reopen_gate_if_wishes_changed(db, UserRepository(db).list_active())


def test_the_first_cycle_forgets_the_gate_rejections(db):
    _user(db, "b@example.com")
    one = make_job(url="https://example.com/1")
    two = make_job(url="https://example.com/2")
    db.save(one, filter_reason="gate:metier")
    db.save(two, filter_reason="gate:aucun_compte")

    assert _reopen(db) == 2
    assert not db.exists(one.id) and not db.exists(two.id)


def test_nothing_changed_nothing_forgotten(db):
    _user(db, "b@example.com")
    _reopen(db)
    refused = make_job(url="https://example.com/1")
    db.save(refused, filter_reason="gate:metier")

    assert _reopen(db) == 0
    assert db.exists(refused.id)


def test_a_saved_form_reopens_at_the_next_cycle(db):
    from src import user_prefs
    other = _user(db, "b@example.com")
    _reopen(db)
    refused = make_job(url="https://example.com/1")
    db.save(refused, filter_reason="gate:metier")

    user_prefs.save(db, other.id, user_prefs.UserPreferences())

    assert _reopen(db) == 1
    assert not db.exists(refused.id)


def test_an_account_switched_on_or_off_reopens(db):
    other = _user(db, "b@example.com")
    _reopen(db)
    for active in (False, True):
        refused = make_job(url=f"https://example.com/{active}")
        db.save(refused, filter_reason="gate:metier")
        UserRepository(db).set_active(other.id, active)

        assert _reopen(db) == 1
        assert not db.exists(refused.id)


def test_only_the_gate_is_ever_forgotten(db):
    _user(db, "b@example.com")
    kept = {"stale:60": 1, "llm_failed": 2, "title:out_of_scope": 3}
    for reason, n in kept.items():
        db.save(make_job(url=f"https://example.com/{n}"), filter_reason=reason)

    assert _reopen(db) == 0
    for reason, n in kept.items():
        job = make_job(url=f"https://example.com/{n}")
        assert db.get_filter_reason(job.id) == reason


def test_migration_44_indexes_the_job_columns(db):
    """Deleting a job scans the tables that reference it: without an index on
    job_id, forgetting thousands of rows holds the write lock for seconds."""
    with db._conn() as conn:
        scores = {r[1] for r in conn.execute("PRAGMA index_list(user_job_scores)")}
        actions = {r[1] for r in conn.execute("PRAGMA index_list(outreach_actions)")}

    assert "idx_user_job_scores_job" in scores
    assert "idx_outreach_actions_job" in actions


def test_the_preview_gives_the_scores_that_scoring_writes(db):
    """The form preview and `score_jobs` share `judge`: a refined job keeps its
    axes in both."""
    from src.personal_scoring import UserScores, preview, score_jobs
    from tests.scoring_fixtures import make_finance, make_sp
    alice = _user(db, "alice@example.fr")
    finance = make_finance()
    for i, title in enumerate(["Data Engineer", "Analytics Engineer",
                               "Head of Data"]):
        db.save(make_job(url=f"https://example.com/{i}", title=title),
                filter_reason=None)
    jobs = db.get_open_retained_jobs()
    refined = next(j for j in jobs if j.title == "Analytics Engineer")
    UserScores(db).upsert(alice.id, refined.id, excluded=None, prescore=40,
                          score=40, axes={"growth": 95, "stack": 95,
                                          "passion": 90, "seniority_fit": "match"},
                          refined_at="2026-09-21T10:00:00+00:00")
    sp = make_sp(title_exclude=["head of"])

    seen = preview(db, alice.id, sp, finance, digest_threshold=0,
                 alert_threshold=100)
    score_jobs(db, alice.id, sp, finance, jobs, new=False)
    written = UserScores(db).rows(alice.id)

    kept = {j.id: r["score"] for j, r in
               ((j, written[j.id]) for j in jobs) if r["excluded"] is None}
    assert seen["kept"] == len(kept) == 2
    assert seen["excluded"] == {"titre": 1}
    assert {t["id"]: t["score"] for t in seen["top"]} == kept
    assert seen["top"][0]["id"] == refined.id     # its refined axes carry it
