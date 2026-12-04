"""The commute axis: from where the reader lives, estimated by distance."""
import pytest

from src import commute, user_prefs
from tests.conftest import make_job

HOME = "fr:city:nantes"


def _job(location, mode="hybrid", days=None):
    job = make_job(location=location)
    job.work_mode = mode
    job.onsite_days_per_week = days
    return job


def test_minutes_grow_with_distance_car_then_train():
    assert commute.minutes_for(0) == 10
    assert commute.minutes_for(60) == 76
    assert commute.minutes_for(300) == 180
    assert commute.minutes(HOME, _job("Nantes, France")) <= 15
    assert commute.minutes(HOME, _job("Paris")) > 150


def test_no_home_or_no_place_no_estimate():
    assert commute.minutes(None, _job("Rennes")) is None
    assert commute.score(_job("Rennes"), None, 45) is None
    assert commute.score(_job("France"), HOME, 45) is None


def test_the_score_falls_with_the_trip_and_the_days_on_site():
    near = commute.score(_job("Nantes, France", "onsite"), HOME, 45)
    far = commute.score(_job("Rennes", "onsite"), HOME, 45)
    far_hybrid = commute.score(_job("Rennes", "hybrid", days=1), HOME, 45)
    assert near > far_hybrid > far
    assert commute.score(_job("Paris", "remote"), HOME, 45) == 100


def test_a_longer_maximum_is_kinder():
    job = _job("Angers", "onsite")
    assert commute.score(job, HOME, 90) > commute.score(job, HOME, 30)


def test_the_home_must_be_a_known_place():
    assert user_prefs.validate({"home_place": HOME}).home_place == HOME
    assert user_prefs.validate({}).home_place is None
    with pytest.raises(user_prefs.PreferencesError):
        user_prefs.validate({"home_place": "fr:city:atlantis"})
    assert user_prefs.validate({}).commute_max_minutes == 45


def test_the_place_axis_becomes_the_commute_once_a_home_is_set():
    from src.personal_scoring import _money_and_housing
    from src.config import CityCost, FinanceConfig
    finance = FinanceConfig(current_net_monthly=2500, baseline_city="nantes",
                            cities={"nantes": CityCost(rent=700, living=900, tax_rate=0.1)})
    with_home = user_prefs.to_scoring(user_prefs.validate({"home_place": HOME}))
    job = _job("Rennes", "onsite")
    assert _money_and_housing(job, finance, with_home)[1] == commute.score(job, HOME, 45)
