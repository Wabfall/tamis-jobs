"""Quarter, project 4: relative thresholds and the score's fidelity."""
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src import fidelity, migrations, thresholds, user_prefs
from src.database import Database
from src.personal_scoring import UserScores
from tests.conftest import make_job
from tests.user_fixtures import make_user


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "t.db"))


def _sp(mode="relative", alert=74, digest=55, refine=55):
    return SimpleNamespace(threshold_mode=mode, alert_threshold=alert,
                           digest_threshold=digest, refine_threshold=refine,
                           weights={"growth": 30, "stack": 30, "passion": 20,
                                    "money": 10, "housing": 10})


def _scores(db, user_id, values, *, days_ago=1, excluded_every=0):
    seen = datetime.now(timezone.utc) - timedelta(days=days_ago)
    for i, value in enumerate(values):
        job = make_job(url=f"https://x.test/{user_id}/{days_ago}/{i}")
        job.first_seen = job.last_seen = seen
        db.save(job, filter_reason=None)
        excluded = "zone:x" if excluded_every and i % excluded_every == 0 else None
        UserScores(db).upsert(user_id, job.id, excluded=excluded, prescore=value,
                              score=value, axes={}, refined_at=None)


def test_the_quantile_keeps_the_boundary_and_its_ties():
    assert thresholds._quantile(list(range(1, 101)), 0.05) == 96
    assert thresholds._quantile([50] * 10 + [90], 0.05) == 90
    assert thresholds._quantile([10, 20], 0.25) == 20


def test_absolute_mode_is_the_points_as_set(db):
    applied = thresholds.effective(db, 1, _sp("absolute"))
    assert (applied.mode, applied.alert, applied.digest) == ("absolute", 74, 55)


def test_relative_mode_reads_the_rank_in_the_last_30_days(db):
    _scores(db, 1, list(range(1, 101)))
    _scores(db, 1, [100] * 50, days_ago=45)          # too old: not counted
    applied = thresholds.effective(db, 1, _sp())
    assert applied.mode == "relative" and applied.sample == 100
    assert (applied.alert, applied.digest) == (96, 76)


def test_excluded_offers_do_not_count_in_the_rank(db):
    _scores(db, 1, list(range(1, 121)), excluded_every=2)
    assert thresholds.effective(db, 1, _sp()).sample == 60


def test_a_new_account_starts_with_reachable_points(db):
    _scores(db, 1, [40] * 10)
    applied = thresholds.effective(db, 1, _sp(alert=99, digest=90))
    assert applied.mode == "cold" and applied.sample == 10
    weights = _sp().weights
    assert applied.alert == min(99, user_prefs.alert_ceiling(weights))
    assert applied.digest <= user_prefs.digest_floor(weights)
    assert applied.digest <= applied.alert


def test_relative_alerts_are_capped_per_day(db):
    day = date(2026, 11, 8)
    assert thresholds.alerts_left(db, 1, "absolute", today=day) is None
    assert thresholds.alerts_left(db, 1, "relative", today=day) == 3
    thresholds.count_alerts(db, 1, 2, today=day)
    assert thresholds.alerts_left(db, 1, "relative", today=day) == 1
    thresholds.count_alerts(db, 1, 5, today=day)
    assert thresholds.alerts_left(db, 1, "relative", today=day) == 0
    assert thresholds.alerts_left(db, 1, "relative", today=date(2026, 11, 9)) == 3


async def test_a_relative_account_gets_alerts_its_points_would_have_silenced(db):
    from src.telegram_notify import send_personal_alerts

    user = make_user(db)
    from src.users import UserRepository
    UserRepository(db).set_chat_id(user.id, "42")
    _scores(db, user.id, list(range(1, 61)), days_ago=0)

    sent = []

    class Notifier:
        async def send_alert(self, chat, job, language=None):
            sent.append(job.id)

    counts = await send_personal_alerts(
        db, Notifier(), UserRepository(db), UserScores(db),
        prefs_for=lambda uid: _sp(alert=99))
    # 99 points would send nothing; the best 5 % of 60 scores = 3 offers.
    assert counts[user.id] == 3 == len(sent)


def test_new_accounts_default_to_relative_and_the_owner_is_pinned(db):
    assert user_prefs.UserPreferences().threshold_mode == "relative"
    data = {"weights": {"growth": 1}}
    with db._conn() as conn:
        conn.execute("INSERT OR REPLACE INTO user_preferences (user_id, data,"
                     " updated_at) VALUES (1, ?, 'x')", (json.dumps(data),))
        migrations._m49_thresholds_and_fidelity(conn)
        stored = json.loads(conn.execute(
            "SELECT data FROM user_preferences WHERE user_id = 1").fetchone()[0])
    assert stored["threshold_mode"] == "absolute"


def test_an_unknown_mode_is_refused():
    with pytest.raises(user_prefs.PreferencesError):
        user_prefs.validate({"threshold_mode": "vibes"})


# --- fidelity ------------------------------------------------------------------

def _rated(db, user_id, pairs):
    for i, (score, rating) in enumerate(pairs):
        job = make_job(url=f"https://r.test/{user_id}/{i}")
        db.save(job, filter_reason=None)
        UserScores(db).upsert(user_id, job.id, excluded=None, prescore=score,
                              score=score, axes={}, refined_at=None)
        db.record_rating(job.id, rating, user_id=user_id)


def test_fidelity_waits_for_enough_ratings(db):
    _rated(db, 1, [(50, 3)] * 5)
    summary = fidelity.summary(db, 1)
    assert summary["rho"] is None and summary["needed"] == fidelity.MIN_RATINGS - 5


def test_fidelity_is_the_rank_correlation_and_lists_the_worst_gaps(db):
    pairs = [(20 + 3 * i, 1 + i // 5) for i in range(20)] + [(95, 1)]
    _rated(db, 1, pairs)
    summary = fidelity.summary(db, 1)
    assert summary["n"] == 21 and 0.5 < summary["rho"] < 1
    assert summary["disagreements"][0]["score"] == 95
    assert summary["disagreements"][0]["rating"] == 1


def test_the_nightly_measure_keeps_one_row_per_day(db):
    _rated(db, 1, [(10 * i, 1 + i % 5) for i in range(20)])
    from src.users import UserRepository
    users = UserRepository(db).list_active()
    fidelity.record_nightly(db, users, day="2026-11-07")
    fidelity.record_nightly(db, users, day="2026-11-07")
    fidelity.record_nightly(db, users, day="2026-11-08")
    history = fidelity.summary(db, 1)["history"]
    assert [h["day"] for h in history] == ["2026-11-07", "2026-11-08"]
