# tests/test_database.py
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.database import Database, advances, band_of
from src.models import Verdict
from tests.conftest import make_job
from tests.user_fixtures import make_user
from tests.conftest import EXAMPLE_CONFIG


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "test.db"))


@pytest.fixture
def search():
    from src.config import SearchConfig

    return SearchConfig(
        alert_threshold=80,
        digest_threshold=55,
        digest_size=5,
        max_age_days=45,
        countries=["FR", "ES"],
        weights={"growth": 30, "passion": 25, "stack": 20, "money": 25},
        data_signals=["data", "analytics"],
        role_signals=["engineer"],
        titles_exclude=[],
        company_blacklist=[],
    )


def test_unknown_job_does_not_exist(db):
    assert db.exists("nope") is False


def test_saved_job_exists(db):
    job = make_job()
    db.save(job, filter_reason=None)
    assert db.exists(job.id) is True


def test_save_is_idempotent(db):
    job = make_job()
    db.save(job, filter_reason=None)
    db.save(job, filter_reason=None)
    assert len(db.get_recent(hours=24)) == 1


def test_filtered_jobs_are_stored_but_excluded_from_recent(db):
    db.save(make_job(), filter_reason="country:PL")
    assert db.get_recent(hours=24) == []


def test_digest_candidates_respect_threshold(db):
    db.save(make_job(url="https://a", score=90), filter_reason=None)
    db.save(make_job(url="https://b", score=40), filter_reason=None)

    results = db.get_digest_candidates(threshold=55)
    assert [j.score for j in results] == [90]


def test_digest_candidates_exclude_already_alerted(db):
    job = make_job(score=90)
    db.save(job, filter_reason=None)
    db.mark_alerted(job.id)

    assert db.get_digest_candidates(threshold=55) == []


def test_round_trip_preserves_risks_list(db):
    job = make_job(risks=["seniority", "language"])
    db.save(job, filter_reason=None)

    restored = db.get_recent(hours=24)[0]
    assert restored.risks == ["seniority", "language"]


def test_feedback_is_recorded_and_read_back(db):
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_feedback(job.id, "up", user_id=1)

    up, down = db.get_feedback_examples(limit=10, user_id=1)
    assert len(up) == 1 and down == []
    assert up[0].id == job.id


def test_feedback_vote_can_be_changed(db):
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_feedback(job.id, "up", user_id=1)
    db.record_feedback(job.id, "down", user_id=1)

    up, down = db.get_feedback_examples(limit=10, user_id=1)
    assert up == [] and len(down) == 1


def test_state_defaults_and_round_trip(db):
    assert db.get_state("paused", default="0") == "0"
    db.set_state("paused", "1")
    assert db.get_state("paused", default="0") == "1"


def test_filter_reason_counts(db):
    db.save(make_job(url="https://a"), filter_reason="country:PL")
    db.save(make_job(url="https://b"), filter_reason="country:PL")
    db.save(make_job(url="https://c"), filter_reason="seniority:head_of")

    counts = db.get_filter_reason_counts(hours=24)
    assert counts["country:PL"] == 2
    assert counts["seniority:head_of"] == 1


def test_round_trip_preserves_other_locations(db):
    job = make_job(also_in=["Berlin", "Amsterdam"])
    db.save(job, filter_reason=None)

    assert db.get_recent(hours=24)[0].also_in == ["Berlin", "Amsterdam"]


def test_round_trip_preserves_estimate_and_housing(db):
    job = make_job(salary_min=55000, salary_max=68000, currency="EUR",
                   salary_is_estimated=True, salary_confidence="medium",
                   housing_difficulty=5, housing_note="Agences opaques.")
    job.score_housing = 0
    db.save(job, filter_reason=None)

    back = db.get_recent(hours=24)[0]
    assert back.salary_is_estimated is True
    assert back.salary_confidence == "medium"
    assert back.housing_difficulty == 5
    assert back.housing_note == "Agences opaques."
    assert back.score_housing == 0


def test_schema_upgrades_a_database_created_before_the_new_columns(tmp_path):
    """CREATE TABLE IF NOT EXISTS never adds a column to an existing table:
    without a migration, an old production database rejects every insert."""
    import sqlite3

    path = str(tmp_path / "ancienne.db")
    old = sqlite3.connect(path)
    old.execute("""
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY, source TEXT NOT NULL, url TEXT NOT NULL,
            title TEXT, company TEXT, location TEXT, country TEXT,
            remote INTEGER DEFAULT 0, salary_min INTEGER, salary_max INTEGER,
            currency TEXT, description TEXT, posted_at TEXT, theme TEXT,
            score INTEGER, score_growth INTEGER, score_passion INTEGER,
            score_stack INTEGER, score_money INTEGER, summary TEXT, risks TEXT,
            language_required TEXT, net_delta_eur INTEGER, filter_reason TEXT,
            first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
            alerted INTEGER DEFAULT 0
        )""")
    old.commit()
    old.close()

    db = Database(path)  # must migrate, not blow up
    job = make_job(housing_difficulty=5, salary_is_estimated=True)
    db.save(job, filter_reason=None)

    back = db.get_recent(hours=24)[0]
    assert back.housing_difficulty == 5
    assert back.salary_is_estimated is True


def test_salary_observations_only_return_published_pairs(db):
    published = make_job(url="https://a", salary_min=50000, salary_max=60000,
                      currency="EUR")
    published.salary_estimate_min, published.salary_estimate_max = 60000, 70000
    db.save(published, filter_reason=None)

    estimated = make_job(url="https://b", salary_min=80000, salary_max=80000,
                      currency="EUR", salary_is_estimated=True)
    estimated.salary_estimate_min, estimated.salary_estimate_max = 80000, 80000
    db.save(estimated, filter_reason=None)

    obs = db.get_salary_observations()

    assert len(obs) == 1, "an estimate compared with itself measures nothing"
    estimation, published_eur, currency_code = obs[0]
    assert estimation == 65000 and published_eur == 55000 and currency_code == "EUR"


def test_implausible_salaries_never_reach_the_calibration_harness(db):
    """A faulty parser has already produced salaries of 2 million. The
    measurement must ignore them rather than draw an absurd factor from them."""
    absurd = make_job(url="https://a", salary_min=2_139_500, salary_max=2_139_500,
                       currency="USD")
    absurd.salary_estimate_min = absurd.salary_estimate_max = 112_500
    db.save(absurd, filter_reason="country:US")

    correct = make_job(url="https://b", salary_min=150_000, salary_max=150_000,
                       currency="USD")
    correct.salary_estimate_min = correct.salary_estimate_max = 160_000
    db.save(correct, filter_reason="country:US")

    obs = db.get_salary_observations()
    assert len(obs) == 1
    assert obs[0][1] == 150_000


def test_implausible_salaries_are_not_queued_for_estimation(db):
    db.save(make_job(url="https://a", salary_min=2_139_500, currency="USD"),
            filter_reason="country:US")
    assert db.get_jobs_awaiting_estimate(limit=10) == []


def test_a_corrupted_upper_bound_also_disqualifies_the_observation(db):
    """Plausible min, absurd max: bounding the minimum alone let through
    medians at two million."""
    job = make_job(url="https://a", salary_min=150_000, salary_max=4_000_000,
                   currency="USD")
    job.salary_estimate_min = job.salary_estimate_max = 140_000
    db.save(job, filter_reason="country:US")

    assert db.get_salary_observations() == []
    assert db.get_jobs_awaiting_estimate(limit=10) == []


def test_round_trip_preserves_the_seniority_verdict(db):
    """The field was computed then lost on saving: it was neither in the
    schema, nor in the INSERT, nor in the migration."""
    job = make_job()
    job.seniority_fit = "under"
    db.save(job, filter_reason=None)

    assert db.get_recent(hours=24)[0].seniority_fit == "under"


# --- board and missing skills ------------------------------------------------


def test_board_and_missing_skills_survive_a_round_trip(db):
    job = make_job(board="qonto")
    job.missing_skills = ["Airflow", "Terraform"]
    db.save(job, filter_reason=None)

    stored = db.get_by_id(job.id)
    assert stored.board == "qonto"
    assert stored.missing_skills == ["Airflow", "Terraform"]


def test_missing_skills_are_counted_by_posting_not_by_mention(db):
    for i, skills in enumerate([["Airflow", "Airflow"], ["Airflow"], ["Scala"]]):
        job = make_job(url=f"https://x/{i}")
        job.missing_skills = skills
        db.save(job, filter_reason=None)

    skills, considered = db.get_missing_skills(days=30)
    assert considered == 3
    assert skills[0] == ("Airflow", 2)


def test_missing_skills_ignore_filtered_postings(db):
    job = make_job(url="https://kept")
    job.missing_skills = ["Airflow"]
    db.save(job, filter_reason=None)
    rejected = make_job(url="https://dropped")
    rejected.missing_skills = ["Scala"]
    db.save(rejected, filter_reason="country:US")

    skills, considered = db.get_missing_skills(days=30)
    assert considered == 1
    assert [name for name, _ in skills] == ["Airflow"]


def test_board_activity_separates_retained_from_seen(db):
    db.save(make_job(url="https://a", board="qonto"), filter_reason=None)
    db.save(make_job(url="https://b", board="qonto"), filter_reason="title:out_of_scope")
    db.save(make_job(url="https://c", board="suno"), filter_reason="country:US")

    activity = db.get_board_activity(days=30)
    assert activity["qonto"] == {"seen": 2, "retained": 1, "cities": 1}
    assert activity["suno"]["retained"] == 0


def test_board_activity_counts_distinct_cities(db):
    db.save(make_job(url="https://a", board="qonto", location="Paris, France"),
            filter_reason=None)
    db.save(make_job(url="https://b", board="qonto", location="Berlin, Germany"),
            filter_reason=None)

    assert db.get_board_activity(days=30)["qonto"]["cities"] == 2


def test_board_activity_ignores_sources_without_a_board(db):
    db.save(make_job(url="https://a", source="jobspy"), filter_reason=None)
    assert db.get_board_activity(days=30) == {}


# --- offers still open -------------------------------------------------------


def _age_last_seen(db, job_id, hours):
    from datetime import datetime, timedelta, timezone
    import sqlite3

    conn = sqlite3.connect(db._path)
    conn.execute(
        "UPDATE jobs SET last_seen = ? WHERE id = ?",
        ((datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(), job_id),
    )
    conn.commit()
    conn.close()


def test_top_drops_a_board_posting_no_longer_seen(db):
    """A board returns its full content: missing means withdrawn."""
    job = make_job(source="greenhouse", score=90)
    db.save(job, filter_reason=None)
    _age_last_seen(db, job.id, hours=72)

    assert db.get_top() == []


def test_top_keeps_a_board_posting_seen_recently(db):
    job = make_job(source="greenhouse", score=90)
    db.save(job, filter_reason=None)
    _age_last_seen(db, job.id, hours=6)

    assert [j.id for j in db.get_top()] == [job.id]


def test_top_keeps_an_aggregator_posting_gone_quiet(db):
    """JobSpy only returns recent ads and gets blocked: its silence does not
    prove an offer is closed."""
    job = make_job(source="jobspy", score=90)
    db.save(job, filter_reason=None)
    _age_last_seen(db, job.id, hours=240)

    assert [j.id for j in db.get_top()] == [job.id]


def test_search_also_hides_closed_board_postings(db):
    job = make_job(source="greenhouse", title="Data Engineer", score=80)
    db.save(job, filter_reason=None)
    _age_last_seen(db, job.id, hours=72)

    assert db.search("data") == []


# --- calibration queue -------------------------------------------------------


def test_calibration_queue_serves_the_least_measured_market_first(db):
    """Served by recency, the queue filled with American ads while the euro
    bucket — the only one that counts — stayed empty."""
    for i in range(5):
        measured = make_job(url=f"https://usd/{i}", salary_min=100000,
                            salary_max=120000, currency="USD")
        measured.salary_estimate_min = 110000
        measured.salary_estimate_max = 130000
        db.save(measured, filter_reason=None)

    db.save(make_job(url="https://usd/new", salary_min=100000, salary_max=120000,
                     currency="USD"), filter_reason=None)
    db.save(make_job(url="https://eur/old", salary_min=55000, salary_max=65000,
                     currency="EUR"), filter_reason=None)

    awaiting = db.get_jobs_awaiting_estimate(limit=2)
    assert awaiting[0].currency == "EUR"


def test_update_scores_writes_back_only_the_derived_fields(db):
    job = make_job(score=50, summary="Pipeline.", score_growth=70)
    db.save(job, filter_reason=None)

    job.score = 81
    job.score_money = 60
    job.summary = "modifié après coup"
    db.update_scores(job)

    stored = db.get_by_id(job.id)
    assert stored.score == 81
    assert stored.score_money == 60
    assert stored.summary == "Pipeline."


def test_update_annotations_writes_back_everything_a_reread_changes(db):
    """The backfill pays a real model call per offer (`llm.score_job` then
    `apply_score`): everything this reading produces must survive in the
    database, otherwise the call is paid for nothing. Before this fix, only
    nine columns were written: `risks` and `missing_skills` — shown to the user
    by the notifier and /desk — stayed the old prompt's on the whole rerated
    stock."""
    job = make_job(score=50, summary="Ancien resume.", score_growth=40,
                   score_passion=40, score_stack=40, risks=["language"],
                   )
    job.missing_skills = ["dbt"]
    db.save(job, filter_reason=None)

    # Everything a full reading by the model can change.
    job.role_family = "data_eng"
    job.years_required = 3
    job.onsite_days_per_week = 2
    job.score_growth = 80
    job.score_passion = 70
    job.score_stack = 90
    job.score_money = 60
    job.score_housing = 40
    job.summary = "Nouveau resume, ecrit par le modele au second passage."
    job.risks = ["seniority", "onsite"]
    job.missing_skills = ["kubernetes", "airflow"]
    job.language_required = "en"
    job.seniority_fit = "under"
    job.net_delta_eur = 1200
    job.housing_difficulty = 3
    job.housing_note = "Marche tendu."
    job.salary_estimate_min = 45000
    job.salary_estimate_max = 55000
    job.score = 77

    db.update_annotations(job)

    stored = db.get_by_id(job.id)
    assert stored.role_family == "data_eng"
    assert stored.years_required == 3
    assert stored.onsite_days_per_week == 2
    assert stored.score_growth == 80
    assert stored.score_passion == 70
    assert stored.score_stack == 90
    assert stored.score_money == 60
    assert stored.score_housing == 40
    assert stored.summary == "Nouveau resume, ecrit par le modele au second passage."
    assert stored.risks == ["seniority", "onsite"]
    assert stored.missing_skills == ["kubernetes", "airflow"]
    assert stored.language_required == "en"
    assert stored.seniority_fit == "under"
    assert stored.net_delta_eur == 1200
    assert stored.housing_difficulty == 3
    assert stored.housing_note == "Marche tendu."
    assert stored.salary_estimate_min == 45000
    assert stored.salary_estimate_max == 55000
    assert stored.score == 77


def test_update_annotations_persists_a_salary_estimated_on_second_reading(db):
    """An offer without a published salary: the estimate produced by the
    model's second pass must survive. Before this fix it was computed by
    `apply_score` then thrown away, because `update_annotations` wrote neither
    `salary_min`, nor `currency`, nor `salary_is_estimated`."""
    job = make_job(salary_min=None, salary_max=None, currency=None)
    db.save(job, filter_reason=None)

    # What `apply_score` writes on `job` when the offer announced no salary:
    # the estimate, corrected for the bias, becomes the value kept.
    job.role_family = "data_eng"
    job.salary_min = 42000
    job.salary_max = 48000
    job.currency = "EUR"
    job.salary_is_estimated = True
    job.salary_confidence = "medium"

    db.update_annotations(job)

    stored = db.get_by_id(job.id)
    assert stored.salary_min == 42000
    assert stored.salary_max == 48000
    assert stored.currency == "EUR"
    assert stored.salary_is_estimated is True
    assert stored.salary_confidence == "medium"


def test_get_scored_jobs_skips_jobs_without_axes(db):
    complete = make_job(url="https://a", score=60, score_growth=70,
                       score_stack=80, score_passion=0)
    db.save(complete, filter_reason=None)
    db.save(make_job(url="https://b"), filter_reason=None)

    assert [j.id for j in db.get_scored_jobs()] == [complete.id]


def test_migration_adds_the_board_and_skills_columns(tmp_path):
    """The production database already exists: without a schema upgrade, every
    insert would fail on the two new columns."""
    import sqlite3

    path = str(tmp_path / "ancienne.db")
    old = sqlite3.connect(path)
    old.execute("""
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY, source TEXT NOT NULL, url TEXT NOT NULL,
            title TEXT, company TEXT, location TEXT, country TEXT,
            remote INTEGER DEFAULT 0, salary_min INTEGER, salary_max INTEGER,
            currency TEXT, description TEXT, posted_at TEXT, theme TEXT,
            score INTEGER, score_growth INTEGER, score_passion INTEGER,
            score_stack INTEGER, score_money INTEGER, summary TEXT, risks TEXT,
            language_required TEXT, net_delta_eur INTEGER, filter_reason TEXT,
            first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
            alerted INTEGER DEFAULT 0
        )""")
    old.commit()
    old.close()

    db = Database(path)
    job = make_job(board="qonto")
    job.missing_skills = ["Airflow"]
    db.save(job, filter_reason=None)

    stored = db.get_by_id(job.id)
    assert stored.board == "qonto"
    assert stored.missing_skills == ["Airflow"]


# --- reconsidering rule rejections -------------------------------------------


def test_forget_rule_rejections_drops_every_rule_verdict(db):
    """A stored rejection freezes the day's config, and the cycle tests exists
    before filtering: widening a signal only touched offers not seen yet."""
    db.save(make_job(url="https://a"), filter_reason="title:out_of_scope")
    db.save(make_job(url="https://b"), filter_reason="seniority:staff")
    db.save(make_job(url="https://c"), filter_reason="country:US")
    kept = make_job(url="https://d")
    db.save(kept, filter_reason=None)

    assert db.forget_rule_rejections() == 3
    assert db.exists(kept.id) is True


def test_forget_rule_rejections_spares_our_own_failures(db):
    """llm_failed and error are already retried on their own: erasing them
    would lose their trace for no gain."""
    failure = make_job(url="https://a")
    db.save(failure, filter_reason="llm_failed")
    error = make_job(url="https://b")
    db.save(error, filter_reason="error")

    assert db.forget_rule_rejections() == 0
    assert db.exists(failure.id) is True
    assert db.exists(error.id) is True


def test_forget_rule_rejections_can_target_one_motive(db):
    db.save(make_job(url="https://a"), filter_reason="title:out_of_scope")
    hors_zone = make_job(url="https://b")
    db.save(hors_zone, filter_reason="country:US")

    assert db.forget_rule_rejections("title") == 1
    assert db.exists(hors_zone.id) is True


def test_a_forgotten_rejection_is_judged_again(db):
    """The point of the whole exercise: the forgotten row must become new
    again."""
    job = make_job(title="ML Engineer")
    db.save(job, filter_reason="title:out_of_scope")
    db.forget_rule_rejections()

    assert db.exists(job.id) is False


class TestRecheckAndRefresh:
    """The two ways a stored row went stale, and could not be repaired.

    /reconsider only ever propagated a loosening. A tightening — Europe to
    France, a newly excluded title — never reached what had already been
    accepted: those rows kept filter_reason NULL and went on feeding the
    digest. Measured on 2026-09-13: 1002 European postings collected under the
    August profile were still candidates weeks after the switch to France.
    """

    def _db(self, tmp_path):
        from src.database import Database
        return Database(str(tmp_path / "t.db"))

    def _job(self, **kw):
        from src.models import Job
        job = Job(source="freework", url="https://x/" + kw.get("url", "1"),
                  title=kw.get("title", "Data Engineer"), company="ACME",
                  location=kw.get("location", "Paris"),
                  country=kw.get("country", "FR"), description="d",
                  posted_at=None, theme="data")
        job.contract = kw.get("contract", "permanent")
        job.score = 70
        return job

    def test_a_posting_now_out_of_scope_is_retired(self, tmp_path):
        from src.config import load_config
        import os
        os.environ.setdefault("TELEGRAM_TOKEN", "t")
        os.environ.setdefault("TELEGRAM_CHAT_ID", "42")
        search = load_config(EXAMPLE_CONFIG).search
        db = self._db(tmp_path)
        db.save(self._job(url="fr", country="FR"), filter_reason=None)
        db.save(self._job(url="es", country="ES"), filter_reason=None)

        reason_counts = db.recheck_accepted(search)

        assert reason_counts.get("country") == 1
        with db._conn() as c:
            rest = c.execute(
                "SELECT country FROM jobs WHERE filter_reason IS NULL"
            ).fetchall()
        assert [r["country"] for r in rest] == ["FR"]

    def test_the_retired_posting_keeps_a_reason_so_reconsider_can_recover_it(self, tmp_path):
        from src.config import load_config
        search = load_config(EXAMPLE_CONFIG).search
        db = self._db(tmp_path)
        db.save(self._job(url="es", country="ES"), filter_reason=None)
        db.recheck_accepted(search)

        with db._conn() as c:
            reason = c.execute("SELECT filter_reason r FROM jobs").fetchone()["r"]
        assert reason.startswith("country:")

    def test_refresh_writes_a_field_that_insert_or_ignore_could_not(self, tmp_path):
        """save() inserts OR IGNORE and the cycle skips an existing row, so a
        column added later kept its default for ever — every Free-Work mission
        was stored as permanent and announced in Telegram as a CDI."""
        db = self._db(tmp_path)
        db.save(self._job(url="m", contract="permanent"), filter_reason=None)

        fixed = self._job(url="m", contract="contractor")
        fixed.tjm_min, fixed.tjm_max, fixed.duration_months = 550, 650, 12
        db.refresh_volatile(fixed)

        stored = db.get_by_id(fixed.id)
        assert stored.contract == "contractor"
        assert (stored.tjm_min, stored.tjm_max, stored.duration_months) == (550, 650, 12)

    def test_refresh_leaves_the_model_verdicts_alone(self, tmp_path):
        """They cost a call; /rescore is what redoes them."""
        db = self._db(tmp_path)
        job = self._job(url="s")
        db.save(job, filter_reason=None)

        db.refresh_volatile(self._job(url="s", contract="contractor"))

        assert db.get_by_id(job.id).score == 70


def test_feedback_reasons_are_read_back(db):
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_feedback(job.id, "down", reasons=["loin", "esn"], user_id=1)

    assert db.get_feedback(job.id, user_id=1) == Verdict(None, "down", ["loin", "esn"], None)


def test_a_vote_without_reasons_keeps_the_reasons_already_given(db):
    """Telegram's 👎 button sends no reason. If it erased those entered on the
    board, the label set would silently empty on every re-vote from the phone."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_feedback(job.id, "down", reasons=["loin"], user_id=1)
    db.record_feedback(job.id, "down", user_id=1)

    assert db.get_feedback(job.id, user_id=1) == Verdict(None, "down", ["loin"], None)


def test_an_empty_list_clears_the_reasons(db):
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_feedback(job.id, "down", reasons=["loin"], user_id=1)
    db.record_feedback(job.id, "down", reasons=[], user_id=1)

    assert db.get_feedback(job.id, user_id=1) == Verdict(None, "down", [], None)


def test_changing_the_verdict_drops_the_reasons_of_the_previous_one(db):
    """Reasons belong to a verdict: "too far" justifies a refusal, it makes no
    sense under a yes. A changing verdict therefore leaves its reasons behind,
    otherwise the page would show a yes justified by a refusal."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_feedback(job.id, "down", reasons=["loin", "esn"], user_id=1)
    db.record_feedback(job.id, "up", user_id=1)

    assert db.get_feedback(job.id, user_id=1) == Verdict(None, "up", [], None)


def test_clearing_a_verdict_removes_the_row(db):
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_feedback(job.id, "up", user_id=1)
    db.clear_feedback(job.id, user_id=1)

    assert db.get_feedback(job.id, user_id=1) == Verdict(None, None, [], None)
    up, down = db.get_feedback_examples(limit=10, user_id=1)
    assert up == [] and down == []


def test_clearing_a_verdict_that_was_never_given_is_not_an_error(db):
    db.clear_feedback("jamais-vote", user_id=1)
    assert db.get_feedback("jamais-vote", user_id=1) == Verdict(None, None, [], None)


def test_migration_adds_the_reasons_column(tmp_path):
    """An already deployed database does not have the column: CREATE TABLE IF
    NOT EXISTS leaves the table intact, so only _add_missing_columns can add
    it."""
    import sqlite3

    path = str(tmp_path / "ancienne.db")
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE feedback (
               job_id TEXT PRIMARY KEY,
               vote TEXT NOT NULL,
               created_at TEXT NOT NULL
           )"""
    )
    conn.execute(
        "INSERT INTO feedback VALUES ('vieux', 'up', '2026-09-01T00:00:00+00:00')"
    )
    conn.commit()
    conn.close()

    db = Database(path)  # must migrate, not blow up

    assert db.get_feedback("vieux", user_id=1) == Verdict(None, "up", [], None)
    db.record_feedback("vieux", "down", reasons=["poste"], user_id=1)
    assert db.get_feedback("vieux", user_id=1) == Verdict(None, "down", ["poste"], None)


class TestBoard:
    """The board shows what is open now, verdict included.

    It does not take the digest threshold: it is precisely below the threshold
    that the score's false negatives hide, and they are the most useful labels.
    """

    def _db(self, tmp_path):
        return Database(str(tmp_path / "board.db"))

    def test_a_retained_scored_posting_is_on_the_board(self, tmp_path):
        db = self._db(tmp_path)
        job = make_job(score=40)
        db.save(job, filter_reason=None)

        rows = db.get_board(user_id=1)

        assert len(rows) == 1
        board_job, verdict, status = rows[0]
        assert board_job.id == job.id
        assert (verdict, status) == (Verdict(None, None, [], None), None)

    def test_a_filtered_posting_is_not_on_the_board(self, tmp_path):
        db = self._db(tmp_path)
        db.save(make_job(score=90), filter_reason="country:PL")

        assert db.get_board(user_id=1) == []

    def test_an_unscored_posting_is_not_on_the_board(self, tmp_path):
        db = self._db(tmp_path)
        db.save(make_job(), filter_reason=None)   # score reste None

        assert db.get_board(user_id=1) == []

    def test_a_board_posting_unseen_for_three_days_is_gone(self, tmp_path):
        """greenhouse returns the full board on every cycle: no longer seeing
        the offer means it was withdrawn."""
        db = self._db(tmp_path)
        job = make_job(source="greenhouse", score=80)
        job.last_seen = datetime.now(timezone.utc) - timedelta(days=3)
        db.save(job, filter_reason=None)

        assert db.get_board(user_id=1) == []

    def test_an_aggregator_posting_older_than_the_window_is_gone(self, tmp_path):
        """JobSpy proves nothing by its silence: age decides."""
        db = self._db(tmp_path)
        job = make_job(source="jobspy", url="https://x/1", score=80)
        job.first_seen = datetime.now(timezone.utc) - timedelta(days=20)
        job.last_seen = job.first_seen
        db.save(job, filter_reason=None)

        assert db.get_board(user_id=1) == []

    def test_the_verdict_and_the_status_travel_with_the_posting(self, tmp_path):
        db = self._db(tmp_path)
        job = make_job(score=70)
        db.save(job, filter_reason=None)
        db.record_feedback(job.id, "down", reasons=["esn"], user_id=1)
        db.set_application_status(job.id, "sent", user_id=1)

        _, verdict, status = db.get_board(user_id=1)[0]

        assert (verdict.vote, verdict.reasons, status) == ("down", ["esn"], "sent")

    def test_the_board_carries_the_verdict_whole(self, tmp_path):
        """The rating and the sentence travel with the row: the page must be
        able to show them without opening the offer to know they exist."""
        db = self._db(tmp_path)
        job = make_job(score=84)
        db.save(job, filter_reason=None)
        db.record_rating(job.id, 4, comment="Belle stack.", user_id=1)

        (_, verdict, status), = db.get_board(user_id=1)

        assert verdict == Verdict(4, "up", [], "Belle stack.")
        assert status is None

    def test_the_board_is_ordered_by_score(self, tmp_path):
        db = self._db(tmp_path)
        db.save(make_job(url="https://a", score=40), filter_reason=None)
        db.save(make_job(url="https://b", score=84), filter_reason=None)
        db.save(make_job(url="https://c", score=61), filter_reason=None)

        assert [j.score for j, *_ in db.get_board(user_id=1)] == [84, 61, 40]

    def test_a_tie_on_score_is_broken_the_same_way_at_every_call(self, tmp_path):
        """The front end sorts again, but its last tie-break is the title: two
        offers with the same score and title fall back on the order returned
        here. Without a tie-break, sqlite is free to change it from one load to
        the next, and the keyboard cursor would jump on its own."""
        db = self._db(tmp_path)
        db.save(make_job(url="https://b", score=70), filter_reason=None)
        db.save(make_job(url="https://a", score=70), filter_reason=None)

        order = [j.id for j, *_ in db.get_board(user_id=1)]

        assert order == sorted(order)
        assert [j.id for j, *_ in db.get_board(user_id=1)] == order

    def test_an_empty_database_gives_an_empty_board(self, tmp_path):
        assert self._db(tmp_path).get_board(user_id=1) == []


def test_the_scale_maps_to_three_bands():
    """The `vote` of a rated row is its band: it is what the model's examples,
    the Workbench and /suivi read."""
    assert [band_of(n) for n in (1, 2, 3, 4, 5)] == [
        "down", "down", "meh", "up", "up"]


def test_the_rating_columns_are_added_to_an_existing_database(tmp_path):
    """A database already in service does not go through CREATE TABLE: without
    a schema upgrade, writing a rating would fail on "no such column"."""
    path = str(tmp_path / "vieille.db")
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE feedback (
            job_id TEXT PRIMARY KEY, vote TEXT NOT NULL, created_at TEXT NOT NULL)""")

    Database(path)

    with sqlite3.connect(path) as conn:
        columns = {r[1] for r in conn.execute("PRAGMA table_info(feedback)")}
    assert {"rating", "comment"} <= columns


def test_a_rating_is_read_back_with_its_band(db):
    job = make_job()
    db.save(job, filter_reason=None)

    db.record_rating(job.id, 5, user_id=1)

    assert db.get_feedback(job.id, user_id=1) == Verdict(5, "up", [], None)


def test_a_rating_carries_its_reasons_and_its_sentence(db):
    job = make_job()
    db.save(job, filter_reason=None)

    db.record_rating(job.id, 2, reasons=["esn", "loin"],
                     comment="Regie chez un client non nomme.", user_id=1)

    assert db.get_feedback(job.id, user_id=1) == Verdict(
        2, "down", ["esn", "loin"], "Regie chez un client non nomme.")


def test_moving_inside_a_band_keeps_the_reasons(db):
    """1 and 2 say the same thing: the reasons still hold."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_rating(job.id, 2, reasons=["esn"], user_id=1)

    db.record_rating(job.id, 1, user_id=1)

    assert db.get_feedback(job.id, user_id=1).reasons == ["esn"]


def test_crossing_a_band_drops_the_reasons(db):
    """"Too far" does not survive a 5: the vocabulary is that of refusal."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_rating(job.id, 2, reasons=["esn", "loin"], user_id=1)

    db.record_rating(job.id, 5, user_id=1)

    assert db.get_feedback(job.id, user_id=1) == Verdict(5, "up", [], None)


def test_the_sentence_survives_any_change_of_rating(db):
    """A sentence written by hand is not lost because the rating moves."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_rating(job.id, 2, comment="Boite en plan social depuis mars.", user_id=1)

    db.record_rating(job.id, 5, user_id=1)

    assert db.get_feedback(job.id, user_id=1).comment == "Boite en plan social depuis mars."


def test_an_empty_sentence_erases_it(db):
    """Emptying the field erases, whereas sending nothing leaves it in place."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_rating(job.id, 2, comment="A verifier.", user_id=1)

    db.record_rating(job.id, 2, comment="", user_id=1)

    assert db.get_feedback(job.id, user_id=1).comment is None


def test_a_thumb_from_telegram_leaves_no_rating(db):
    """The thumb is a verdict without intensity. If it lands on an already
    rated row, the rating goes: keeping it would make the row lie, its band
    saying "no" and its rating "5"."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_rating(job.id, 5, user_id=1)

    db.record_feedback(job.id, "down", user_id=1)

    assert db.get_feedback(job.id, user_id=1) == Verdict(None, "down", [], None)


def test_a_thumb_that_confirms_the_band_keeps_the_rating(db):
    """A 👍 on a 4 says nothing new: the board must still show the 4, not a
    "former yes" for a vote of the day (audit bug 7)."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_rating(job.id, 4, reasons=[], comment="Belle équipe", user_id=1)

    db.record_feedback(job.id, "up", user_id=1)

    assert db.get_feedback(job.id, user_id=1) == Verdict(4, "up", [], "Belle équipe")


def test_an_unjudged_job_has_an_empty_verdict(db):
    assert db.get_feedback("jamais-juge", user_id=1) == Verdict(None, None, [], None)


def test_the_middle_of_the_scale_is_not_an_example_for_the_model(db):
    """The ten examples sent to the prompt must be the clear-cut cases. A 3 is
    not one, either way — and the absence of an application at a given moment
    often means "not decided yet"."""
    yes = make_job(url="https://a/1")
    meh = make_job(url="https://a/2")
    non = make_job(url="https://a/3")
    for job in (yes, meh, non):
        db.save(job, filter_reason=None)
    db.record_rating(yes.id, 4, user_id=1)
    db.record_rating(meh.id, 3, user_id=1)
    db.record_rating(non.id, 1, user_id=1)

    liked_names, rejected_ones = db.get_feedback_examples(limit=10, user_id=1)

    assert [j.id for j in liked_names] == [yes.id]
    assert [j.id for j in rejected_ones] == [non.id]


def test_the_three_annotations_survive_a_round_trip(tmp_path):
    """role_family, years_required and onsite_days_per_week come back from the
    database.

    Without a column, they would live for one cycle and be lost on restart: the
    scale would only apply to the offers being collected, never to the stock.
    """
    db = Database(str(tmp_path / "jobs.db"))
    job = make_job(url="https://example.com/annotations")
    job.score = 60
    job.score_growth = 70
    job.score_stack = 70
    job.score_passion = 0
    job.role_family = "ops"
    job.years_required = 10
    job.onsite_days_per_week = 5
    db.save(job, filter_reason=None)

    reread = db.get_by_id(job.id)
    assert reread.role_family == "ops"
    assert reread.years_required == 10
    assert reread.onsite_days_per_week == 5


def test_an_unannotated_posting_reads_back_as_none(tmp_path):
    """The stock from before the backfill must not read as a zero.

    Zero days on site is a promise of remote; `None` is a silence. Confusing
    them would grant the Paris exception to 833 silent offers.
    """
    db = Database(str(tmp_path / "jobs.db"))
    job = make_job(url="https://example.com/muet")
    job.score = 60
    db.save(job, filter_reason=None)

    reread = db.get_by_id(job.id)
    assert reread.role_family is None
    assert reread.years_required is None
    assert reread.onsite_days_per_week is None


def test_the_six_statuses_are_accepted(db):
    """The vocabulary goes from four to six: emails set the two new ones, and
    the four old ones keep their meaning."""
    job = make_job()
    db.save(job, filter_reason=None)
    for status in ("prepared", "sent", "acknowledged", "interview",
                   "answered", "rejected"):
        db.set_application_status(job.id, status, user_id=1)
        assert db.get_application_status(job.id, user_id=1) == status


def test_an_unknown_status_is_still_refused(db):
    job = make_job()
    db.save(job, filter_reason=None)
    with pytest.raises(ValueError):
        db.set_application_status(job.id, "peut-etre", user_id=1)


def test_a_status_never_goes_backwards():
    """An automatic acknowledgement arriving after an interview invitation must
    not demote the application: without this rule, the automation silently
    destroys what the user entered themselves."""
    assert advances("sent", "acknowledged") is True
    assert advances("acknowledged", "interview") is True
    assert advances("interview", "acknowledged") is False
    assert advances("answered", "sent") is False


def test_staying_put_is_not_an_advance():
    """An email delivered again, or a second acknowledgement, does not count as
    progress."""
    assert advances("sent", "sent") is False


def test_an_intent_outside_the_closed_list_moves_nothing():
    """An intent outside the closed list moves nothing, silently, rather than
    raising an exception in an hourly task."""
    assert advances("sent", "peut-etre") is False


def test_a_rejection_is_the_only_allowed_step_down():
    """A rejection can arrive at any moment, including after an interview. It
    is the only downward transition."""
    assert advances("interview", "rejected") is True
    assert advances("answered", "rejected") is True
    assert advances("prepared", "rejected") is True


def test_nothing_moves_a_rejected_application():
    """A rejected application is closed: neither a late acknowledgement nor a
    second rejection reopens it."""
    assert advances("rejected", "interview") is False
    assert advances("rejected", "rejected") is False


def test_an_unknown_application_accepts_any_status():
    """The email that creates the row: one applies from one's phone, and the
    first sign of life is the answer."""
    assert advances(None, "acknowledged") is True
    assert advances(None, "rejected") is True


def test_the_pipeline_orders_the_six_statuses(db):
    for index, status in enumerate(("interview", "prepared", "rejected",
                                    "acknowledged", "answered", "sent")):
        job = make_job(url=f"https://ordre/{index}")
        db.save(job, filter_reason=None)
        db.set_application_status(job.id, status, user_id=1)

    statuses = [status for _, status, _ in db.get_pipeline(user_id=1)]
    assert statuses == ["prepared", "sent", "acknowledged", "interview",
                        "answered", "rejected"]


def test_the_email_table_appears_on_an_existing_database(tmp_path):
    """A database already in service goes through CREATE TABLE IF NOT EXISTS on
    every opening: the table arrives without a migration to write."""
    path = str(tmp_path / "ancienne.db")
    Database(path)
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE email_events")

    Database(path)  # reouverture

    with sqlite3.connect(path) as conn:
        names = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "email_events" in names


def test_an_email_event_is_written_once(db):
    """`message_id` as primary key: that is where idempotency holds."""
    moment = datetime.now(timezone.utc)
    for _ in range(2):
        db.record_email_event(
            message_id="m1", thread_id="t1", received_at=moment,
            sender="jobs@qonto.com", subject="Votre candidature",
         user_id=1)
    assert len(db.get_email_events_since(hours=24, user_id=1)) == 1


def test_email_events_since_keeps_only_the_window_recent_first(db):
    """The window and the order are what the function promises: without this
    test, a wrong operator or an invalid ORDER BY would go unnoticed."""
    now = datetime.now(timezone.utc)
    db.record_email_event(message_id="il-y-a-1h", thread_id="t1",
                          received_at=now - timedelta(hours=1),
                          sender="jobs@qonto.com", subject="Objet", user_id=1)
    db.record_email_event(message_id="il-y-a-30h", thread_id="t2",
                          received_at=now - timedelta(hours=30),
                          sender="jobs@qonto.com", subject="Objet", user_id=1)
    db.record_email_event(message_id="il-y-a-5min", thread_id="t3",
                          received_at=now - timedelta(minutes=5),
                          sender="jobs@qonto.com", subject="Objet", user_id=1)

    ids = [event["message_id"] for event in db.get_email_events_since(hours=24, user_id=1)]

    assert ids == ["il-y-a-5min", "il-y-a-1h"]


def test_an_email_event_keeps_its_verdict(db):
    moment = datetime.now(timezone.utc)
    db.record_email_event(
        message_id="m1", thread_id="t1", received_at=moment,
        sender="jobs@qonto.com", subject="Refus", job_id="j1",
        intent="rejection", confidence="high", applied=True,
        decided_at=moment,
     user_id=1)
    event = db.get_email_event("m1", user_id=1)
    assert event["job_id"] == "j1"
    assert event["intent"] == "rejection"
    assert event["applied"] == 1


def test_an_unclassified_email_can_be_classified_later(db):
    """The model did not answer: the row exists for the trace, without an
    intent, and the next cycle takes it up."""
    moment = datetime.now(timezone.utc)
    db.record_email_event(message_id="m1", thread_id="t1", received_at=moment,
                          sender="jobs@qonto.com", subject="Objet", user_id=1)
    assert db.get_email_event("m1", user_id=1)["intent"] is None

    db.record_email_event(message_id="m1", thread_id="t1", received_at=moment,
                          sender="jobs@qonto.com", subject="Objet",
                          job_id="j1", intent="interview", confidence="high", user_id=1)
    assert db.get_email_event("m1", user_id=1)["intent"] == "interview"


def test_re_recording_a_decided_email_does_not_reopen_it(db):
    """Without a guard in the SQL, a new recording without `applied` or
    `decided_at` would reset the verdict to its default values (False, None)
    and reopen an already settled proposal, which would be asked to the user
    again."""
    moment = datetime.now(timezone.utc)
    db.record_email_event(message_id="m1", thread_id="t1", received_at=moment,
                          sender="rh@qonto.com", subject="Entretien ?",
                          job_id="j1", intent="interview", confidence="high", user_id=1)
    db.mark_email_decided("m1", applied=True, user_id=1)

    db.record_email_event(message_id="m1", thread_id="t1", received_at=moment,
                          sender="rh@qonto.com", subject="Entretien ?",
                          job_id="j1", intent="interview", confidence="high", user_id=1)

    event = db.get_email_event("m1", user_id=1)
    assert event["decided_at"] is not None
    assert event["applied"] == 1
    assert db.get_pending_mail_ids(user_id=1) == []


def test_a_second_decision_never_unposts_a_status(db):
    """`applied` does not move back, the same invariant as the new recording.

    The row says what happened: a status set was set. A second decision — an
    old button tapped again in a Telegram thread — must not make it say the
    opposite.
    """
    db.record_email_event(message_id="m1", thread_id="t1",
                          received_at=datetime.now(timezone.utc),
                          sender="rh@qonto.com", subject="Entretien ?",
                          job_id="j1", intent="interview", confidence="high", user_id=1)
    db.mark_email_decided("m1", applied=True, user_id=1)

    db.mark_email_decided("m1", applied=False, user_id=1)

    assert db.get_email_event("m1", user_id=1)["applied"] == 1


def test_the_body_of_an_email_is_never_stored(db):
    """jobs.db travels as a snapshot to the workstation: pouring a mailbox
    archive into it would turn a working file into sensitive data."""
    with sqlite3.connect(db._path) as conn:
        columns = {r[1] for r in conn.execute("PRAGMA table_info(email_events)")}
    assert "body" not in columns
    assert columns == {"user_id", "message_id", "thread_id", "received_at",
                        "sender", "subject", "job_id", "intent", "confidence",
                        "applied", "decided_at"}


def test_a_pending_proposal_is_listed_until_it_is_decided(db):
    moment = datetime.now(timezone.utc)
    db.record_email_event(message_id="m1", thread_id="t1", received_at=moment,
                          sender="rh@qonto.com", subject="Entretien ?",
                          job_id="j1", intent="interview", confidence="low", user_id=1)
    assert db.get_pending_mail_ids(user_id=1) == ["j1"]

    db.mark_email_decided("m1", applied=True, user_id=1)
    assert db.get_pending_mail_ids(user_id=1) == []


def test_a_status_already_posted_is_never_questioned_again(db):
    """`applied` closes the question as much as `decided_at`: a status set
    waits for nothing, and offering it again would invite confirming an already
    advanced application. Both guards are kept separately, because nothing
    forces a row to always carry both."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_email_event(message_id="m1", thread_id="t1",
                          received_at=datetime.now(timezone.utc),
                          sender="rh@qonto.com", subject="Entretien ?",
                          job_id=job.id, intent="interview",
                          confidence="high", applied=True, user_id=1)

    assert db.get_pending_mail_proposals(user_id=1) == []


def test_a_question_about_a_vanished_job_is_not_asked(db):
    """Without the offer, the question would be asked with no title or employer
    — so impossible to settle. Attachment is on a known offer."""
    db.record_email_event(message_id="m1", thread_id="t1",
                          received_at=datetime.now(timezone.utc),
                          sender="rh@qonto.com", subject="Entretien ?",
                          job_id="disparue", intent="interview",
                          confidence="low", user_id=1)

    assert db.get_pending_mail_proposals(user_id=1) == []


def test_a_pending_proposal_carries_what_the_question_needs(db):
    job = make_job(title="Data Engineer", company="Algolia")
    db.save(job, filter_reason=None)
    db.record_email_event(message_id="m1", thread_id="t1",
                          received_at=datetime.now(timezone.utc),
                          sender="rh@algolia.com", subject="Entretien ?",
                          job_id=job.id, intent="interview", confidence="low", user_id=1)

    (question,) = db.get_pending_mail_proposals(user_id=1)

    assert question["title"] == "Data Engineer"
    assert question["company"] == "Algolia"
    assert question["message_id"] == "m1"


def test_a_logged_email_without_a_job_is_not_a_proposal(db):
    """Unmatched: recorded with its sender, a separate list, nothing more."""
    db.record_email_event(message_id="m1", thread_id="t1",
                          received_at=datetime.now(timezone.utc),
                          sender="inconnu@ailleurs.fr", subject="Bonjour", user_id=1)
    assert db.get_pending_mail_ids(user_id=1) == []
    assert db.get_unmatched_emails(user_id=1)[0]["sender"] == "inconnu@ailleurs.fr"


def test_open_applications_skip_the_rejected_ones(db):
    open_job = make_job(url="https://ouverte", company="Qonto")
    close = make_job(url="https://close", company="Doctolib")
    db.save(open_job, filter_reason=None)
    db.save(close, filter_reason=None)
    db.set_application_status(open_job.id, "sent", user_id=1)
    db.set_application_status(close.id, "rejected", user_id=1)

    names = [row["company"] for row in db.get_open_applications(user_id=1)]
    assert names == ["Qonto"]


def test_mail_candidates_include_an_offer_without_an_application(db):
    """The "unknown application, known offer" case: one applies from one's
    phone, and the email fills the tracking."""
    job = make_job(company="Algolia", score=80)
    db.save(job, filter_reason=None)

    candidates = db.get_mail_candidates(user_id=1)

    assert [c["company"] for c in candidates] == ["Algolia"]
    assert candidates[0]["status"] is None


# --- emails per user (Task 11) -----------------------------------------------

def _mail(db, message_id, user_id, **extra):
    db.record_email_event(
        message_id=message_id, thread_id="t", received_at=datetime.now(timezone.utc),
        sender="rh@acme.com", subject="Votre candidature", job_id="j1",
        intent="interview", confidence="low", user_id=user_id, **extra)


def test_email_events_are_kept_apart_per_user(db):
    b = make_user(db)
    _mail(db, "m1", 1)

    assert db.get_email_event("m1", user_id=b.id) is None
    assert db.get_pending_mail_ids(user_id=b.id) == []
    assert db.get_email_events_since(hours=24, user_id=b.id) == []
    assert db.get_pending_mail_ids(user_id=1) == ["j1"]


def test_the_same_message_id_may_exist_in_two_mailboxes(db):
    b = make_user(db)
    _mail(db, "m1", 1)
    _mail(db, "m1", b.id)

    db.mark_email_decided("m1", applied=True, user_id=b.id)

    assert db.get_email_event("m1", user_id=1)["decided_at"] is None
    assert db.get_email_event("m1", user_id=b.id)["decided_at"] is not None


def test_unmatched_mails_are_personal(db):
    b = make_user(db)
    db.record_email_event(
        message_id="orphelin", thread_id="t", received_at=datetime.now(timezone.utc),
        sender="x@inconnu.com", subject="?", user_id=1)

    assert db.get_unmatched_emails(user_id=b.id) == []
    assert len(db.get_unmatched_emails(user_id=1)) == 1


def test_the_migration_gives_mails_and_cursors_to_the_owner(tmp_path, monkeypatch):
    from src import migrations
    from src.users import user_state_key
    path = str(tmp_path / "ancienne.db")
    with monkeypatch.context() as patch:
        patch.setattr(migrations, "MIGRATIONS",
                      [m for m in migrations.MIGRATIONS if m[0] < 5])
        old = Database(path)
        with old._conn() as conn:
            conn.execute(
                "INSERT INTO email_events (message_id, received_at, sender, "
                "subject) VALUES ('m1', '2026-09-01', 'a@b', 's')")
        old.set_state("gmail_last_sync", "2026-09-20T08:00:00+00:00")
        old.set_state("notifications_paused", "1")
        old.set_state("source_health", "{}")

    db = Database(path)

    assert db.get_email_event("m1", user_id=1)["sender"] == "a@b"
    assert db.get_state(user_state_key(1, "gmail_last_sync")) == "2026-09-20T08:00:00+00:00"
    assert db.get_state(user_state_key(1, "notifications_paused")) == "1"
    assert db.get_state("gmail_last_sync") == ""
    assert db.get_state("source_health") == "{}"      # etat commun : intact


# --- batch 4: the facts of the neutral annotation ----------------------------


def test_migration_31_adds_the_three_fact_columns(tmp_path):
    import sqlite3

    path = str(tmp_path / "faits.db")
    Database(path)

    conn = sqlite3.connect(path)
    columns = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
    # The amendment's register (point 1) rather than PRAGMA user_version.
    applied_ones = {r[0] for r in conn.execute(
        "SELECT number FROM schema_migrations")}
    conn.close()

    assert {"sectors", "technologies", "esn"} <= columns
    assert 31 in applied_ones


def test_sectors_technologies_and_esn_survive_a_round_trip(db):
    job = make_job()
    job.sectors = ["musique"]
    job.technologies = ["Python", "dbt"]
    job.esn = False
    db.save(job, filter_reason=None)

    reread = db.get_by_id(job.id)

    assert reread.sectors == ["musique"]
    assert reread.technologies == ["Python", "dbt"]
    assert reread.esn is False


def test_a_posting_never_annotated_keeps_none_not_an_empty_list(db):
    """None says "not through stage 1 yet", [] says "nothing found".

    The backfill takes up None: confusing the two would make every offer
    without technologies be paid for again on each rerun, or annotate none of
    them.
    """
    job = make_job()
    db.save(job, filter_reason=None)

    reread = db.get_by_id(job.id)

    assert reread.sectors is None
    assert reread.technologies is None
    assert reread.esn is None


def test_update_facts_writes_the_annotation_and_leaves_the_score_alone(db):
    """Stage 1 writes facts, never a score.

    Scores are per user and live in user_job_scores; the old prompt's axes stay
    on jobs, and that is what allows going back after the switch.
    """
    job = make_job()
    job.score, job.score_growth, job.score_stack = 61, 70, 72
    db.save(job, filter_reason=None)

    job.role_family = "data_eng"
    job.years_required = 5
    job.onsite_days_per_week = 2
    job.summary = "Pipelines dbt."
    job.risks = ["astreintes"]
    job.language_required = "fr"
    job.sectors = ["musique"]
    job.technologies = ["dbt", "BigQuery"]
    job.esn = False
    job.salary_estimate_min, job.salary_estimate_max = 50000, 60000
    job.score = 99  # must not reach the database
    db.update_facts(job)

    reread = db.get_by_id(job.id)
    assert reread.role_family == "data_eng"
    assert reread.years_required == 5
    assert reread.onsite_days_per_week == 2
    assert reread.summary == "Pipelines dbt."
    assert reread.risks == ["astreintes"]
    assert reread.language_required == "fr"
    assert reread.sectors == ["musique"]
    assert reread.technologies == ["dbt", "BigQuery"]
    assert reread.esn is False
    assert reread.salary_estimate_min == 50000
    assert (reread.score, reread.score_growth, reread.score_stack) == (61, 70, 72)


def test_open_retained_jobs_leave_out_rejected_and_vanished_postings(db):
    from datetime import datetime, timedelta, timezone

    open_job = make_job(url="https://example.com/ouverte")
    db.save(open_job, filter_reason=None)
    rejected_job = make_job(url="https://example.com/rejetee")
    db.save(rejected_job, filter_reason="title:out_of_scope")
    # A Greenhouse board that has no longer returned the offer for five days:
    # it was withdrawn, even if it is still in the database.
    vanished = make_job(url="https://example.com/disparue")
    vanished.last_seen = datetime.now(timezone.utc) - timedelta(days=5)
    db.save(vanished, filter_reason=None)

    ids = [j.id for j in db.get_open_retained_jobs()]

    assert ids == [open_job.id]


def test_recheck_respects_the_esn_tolerance(db, search):
    """`/recheck` judges the stock again: it must follow the same rule as
    collection, otherwise it would reject again what collection just let in."""
    job = make_job(description="Mission chez l'un de nos clients.")
    db.save(job, filter_reason=None)

    assert db.recheck_accepted(search, esn_ok_cdi=True) == {}
    assert db.get_filter_reason(job.id) is None
    assert db.recheck_accepted(search) == {"esn": 1}


def test_recheck_on_the_multi_user_path_keeps_each_account_s_rules(db, search):
    """2026-11-30: account no. 1's title rule set aside 7,562 offers other
    accounts wanted. On that path only the shared rules apply."""
    automation = make_job(url="https://example.com/rpa", title="RPA Developer")
    old = make_job(url="https://example.com/old",
                   posted_at=datetime.now(timezone.utc) - timedelta(days=90))
    db.save(automation, filter_reason=None)
    db.save(old, filter_reason=None)

    assert db.recheck_accepted(search, multi_user=True) == {"stale": 1}
    assert db.get_filter_reason(automation.id) is None
    # The single-account path still applies its title rule.
    assert db.recheck_accepted(search) == {"title": 1}


def test_refresh_esn_flags_marks_kept_offers_by_name_and_text(db):
    named = make_job(url="https://example.com/a", company="Nicholson SAS",
                     description="Python.")
    text = make_job(url="https://example.com/b", company="Acme",
                    description="Mission chez l'un de nos clients.")
    plain = make_job(url="https://example.com/c", company="Deezer",
                     description="Python.")
    gone = make_job(url="https://example.com/d", company="Nicholson SAS")
    for job in (named, text, plain):
        db.save(job, filter_reason=None)
    db.save(gone, filter_reason="stale:60")

    assert db.refresh_esn_flags(["nicholson"]) == 2
    assert db.get_by_id(named.id).esn is True
    assert db.get_by_id(text.id).esn is True
    assert not db.get_by_id(plain.id).esn
    assert not db.get_by_id(gone.id).esn
    # Already marked: nothing to do the second time.
    assert db.refresh_esn_flags(["nicholson"]) == 0


# --- verdicts and applications per user (batch 1, Task 12) -------------------


def test_verdicts_are_personal(db):
    b = make_user(db)
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_rating(job.id, 5, comment="A aime", user_id=1)

    assert db.get_feedback(job.id, user_id=b.id) == Verdict(None, None, [], None)

    db.record_rating(job.id, 1, user_id=b.id)
    assert db.get_feedback(job.id, user_id=1).rating == 5
    assert db.get_feedback(job.id, user_id=b.id).rating == 1


def test_feedback_examples_are_personal(db):
    b = make_user(db)
    job = make_job()
    db.save(job, filter_reason=None)
    db.record_feedback(job.id, "up", user_id=1)

    up, down = db.get_feedback_examples(user_id=b.id)
    assert up == [] and down == []
    up, _ = db.get_feedback_examples(user_id=1)
    assert [j.id for j in up] == [job.id]


def test_applications_are_personal(db):
    b = make_user(db)
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)

    assert db.get_application_status(job.id, user_id=b.id) is None
    assert db.get_pipeline(user_id=b.id) == []
    assert db.get_open_applications(user_id=b.id) == []
    assert len(db.get_pipeline(user_id=1)) == 1


def test_the_board_shows_each_user_his_own_verdict_once(db):
    b = make_user(db)
    job = make_job(score=70)
    db.save(job, filter_reason=None)
    db.record_rating(job.id, 5, user_id=1)
    db.record_rating(job.id, 1, user_id=b.id)
    db.set_application_status(job.id, "sent", user_id=1)

    rows = db.get_board(user_id=b.id)

    assert len(rows) == 1                   # not one row per user
    _, verdict, status = rows[0]
    assert verdict.rating == 1 and status is None


def test_mail_candidates_follow_the_user(db):
    b = make_user(db)
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "rejected", user_id=1)

    assert db.get_mail_candidates(user_id=1) == []
    assert [c["job_id"] for c in db.get_mail_candidates(user_id=b.id)] == [job.id]


def test_deleting_a_user_deletes_his_data(db):
    from src.users import UserRepository
    b = make_user(db)
    job = make_job()
    db.save(job, filter_reason=None)
    for user_id in (1, b.id):
        db.record_rating(job.id, 4, user_id=user_id)
        db.set_application_status(job.id, "sent", user_id=user_id)

    UserRepository(db).delete(b.id)

    with db._conn() as conn:
        assert conn.execute("SELECT DISTINCT user_id FROM feedback").fetchall()[0][0] == 1
        assert conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 1


def test_the_migration_gives_verdicts_and_applications_to_the_owner(tmp_path):
    path = str(tmp_path / "ancienne.db")
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE feedback (job_id TEXT PRIMARY KEY,
                        vote TEXT NOT NULL, created_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE applications (job_id TEXT PRIMARY KEY,
                        generated_at TEXT NOT NULL, letter_path TEXT)""")
        conn.execute("INSERT INTO feedback VALUES ('j1', 'up', '2026-09-01')")
        conn.execute("INSERT INTO applications VALUES ('j1', '2026-09-01', 'l.md')")

    db = Database(path)

    with db._conn() as conn:
        for table in ("feedback", "applications"):
            pk = [r["name"] for r in sorted(
                (r for r in conn.execute(f"PRAGMA table_info({table})") if r["pk"]),
                key=lambda r: r["pk"])]
            assert pk == ["user_id", "job_id"], table
    assert db.get_feedback("j1", user_id=1).vote == "up"
    assert db.get_application_status("j1", user_id=1) == "prepared"


def test_the_base_runs_in_wal_mode(db):
    import sqlite3
    conn = sqlite3.connect(db._path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        conn.close()


def test_a_connection_is_closed_at_the_end_of_its_block(db):
    import sqlite3
    with db._conn() as conn:
        conn.execute("SELECT 1")
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def test_old_rejections_are_purged_and_nothing_else(db):
    from datetime import datetime, timedelta, timezone
    old = datetime.now(timezone.utc) - timedelta(days=90)
    rejected = make_job(url="https://a/rejected")
    kept_retained = make_job(url="https://a/retained", title="Analytics Engineer")
    judged = make_job(url="https://a/judged", title="ML Engineer")
    recent = make_job(url="https://a/recent", title="Data Analyst")
    for job in (rejected, kept_retained, judged):
        job.first_seen = job.last_seen = old
    db.save(rejected, filter_reason="title:out_of_scope")
    db.save(kept_retained, filter_reason=None)
    db.save(judged, filter_reason="zone:far")
    db.save(recent, filter_reason="zone:far")
    db.record_rating(judged.id, 2, user_id=1)

    assert db.purge_stale_rejections() == 1
    assert not db.exists(rejected.id)
    assert all(db.exists(j.id) for j in (kept_retained, judged, recent))
