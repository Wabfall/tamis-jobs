"""Work modes per zone: "Paris, full remote only"."""
import pytest

from src import user_prefs
from src.personal_scoring import hard_filter
from tests.conftest import make_job

PARIS = "fr:city:paris"


def _sp(zone):
    return user_prefs.to_scoring(user_prefs.validate({"zones": [zone], "jobs": ["data_engineer"]}))


def test_modes_are_optional_and_all_three_mean_none():
    plain = user_prefs.validate({"zones": [{"place": PARIS, "bonus": 10}]}).zones[0]
    assert "modes" not in plain
    full = user_prefs.validate({"zones": [{"place": PARIS, "modes": ["remote", "onsite", "hybrid"]}]}).zones[0]
    assert "modes" not in full
    some = user_prefs.validate({"zones": [{"place": PARIS, "modes": ["remote"]}]}).zones[0]
    assert some["modes"] == ["remote"]


def test_bad_modes_are_refused():
    with pytest.raises(user_prefs.PreferencesError):
        user_prefs.validate({"zones": [{"place": PARIS, "modes": []}]})
    with pytest.raises(user_prefs.PreferencesError):
        user_prefs.validate({"zones": [{"place": PARIS, "modes": ["moon"]}]})


def test_an_offer_in_another_mode_is_set_aside_in_that_zone():
    sp = _sp({"place": PARIS, "bonus": 10, "modes": ["remote"]})
    onsite = make_job(location="Paris", url="https://x/1")
    onsite.work_mode = "hybrid"
    assert hard_filter(onsite, sp) == f"zone:hybrid:{PARIS}"
    remote = make_job(location="Paris", url="https://x/2")
    remote.work_mode = "remote"
    assert hard_filter(remote, sp) is None
    unknown = make_job(location="Paris", url="https://x/3")
    unknown.work_mode = None
    assert hard_filter(unknown, sp) is None
