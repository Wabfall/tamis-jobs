"""The scoring defaults the 2026-11-30 users audit corrected.

Measured on the production accounts: money at 100 for whoever left their pay
empty, passion at 100 for whoever declared none, and "Senior / 5 years"
missions at 95-100 for profiles with one or two years.
"""
import dataclasses

from src.llm import ScoreResult
from src.personal_scoring import explain, scoring_weights
from src.preferences import years_points
from src.scorer import (assemble_lines, effective_seniority,
                        estimate_net_delta, housing_difficulty_for)
from src.config import PreferenceConfig
from tests.conftest import make_job
from tests.scoring_fixtures import make_finance, make_sp


# --- money and housing ------------------------------------------------------

def test_an_empty_current_pay_leaves_money_unknown():
    finance = dataclasses.replace(make_finance(), current_net_monthly=0)
    job = make_job(location="Paris, France", salary_min=45000, salary_max=50000,
                   currency="EUR")
    assert estimate_net_delta(job, finance) is None


def test_a_declared_pay_still_gives_a_delta():
    job = make_job(location="Paris, France", salary_min=45000, salary_max=50000,
                   currency="EUR")
    assert estimate_net_delta(job, make_finance()) is not None


def test_no_current_city_means_no_housing_axis():
    finance = dataclasses.replace(make_finance(), baseline_city="")
    job = make_job(location="Paris, France")
    assert housing_difficulty_for(job, finance) == (None, "")


# --- passion ----------------------------------------------------------------

def test_passion_weighs_nothing_when_nothing_feeds_it():
    sp = make_sp(passion_sectors={}, profile_text="")
    assert scoring_weights(sp)["passion"] == 0
    assert scoring_weights(sp)["growth"] == 1


def test_a_declared_sector_keeps_passion():
    assert scoring_weights(make_sp())["passion"] == 1


def test_a_written_background_keeps_passion():
    sp = make_sp(passion_sectors={}, profile_text="J'aime la musique.")
    assert scoring_weights(sp)["passion"] == 1


def test_a_passion_of_100_no_longer_lifts_an_empty_profile():
    sp = make_sp(passion_sectors={}, profile_text="")
    job = make_job()
    out = explain(job, sp, make_finance(),
                  {"growth": 60, "stack": 60, "passion": 100,
                   "seniority_fit": "match"})
    assert out["total"] == 60
    assert "passion" not in out["axes"]


# --- experience -------------------------------------------------------------

def test_the_gap_with_the_declared_experience_costs():
    job = make_job()
    job.years_required = 5
    # One year declared: four missing, six points each.
    assert years_points(job, {}, years_experience=1) == 24


def test_a_two_year_stretch_is_free():
    job = make_job()
    job.years_required = 3
    assert years_points(job, {}, years_experience=1) == 0


def test_the_gap_is_capped():
    job = make_job()
    job.years_required = 15
    assert years_points(job, {}, years_experience=1) == 36


def test_the_absolute_thresholds_still_apply_and_the_larger_wins():
    job = make_job()
    job.years_required = 10
    assert years_points(job, {"at_least_9": 100}, years_experience=1) == 100
    assert years_points(job, {"at_least_9": 15}, years_experience=8) == 15


def test_the_relative_rule_leaves_experienced_profiles_alone():
    """Account no. 1 (four years) keeps its own steps: 7 years costs 6."""
    job = make_job()
    job.years_required = 7
    assert years_points(job, {"at_least_7": 6}, years_experience=4) == 6


def test_unknown_experience_keeps_the_old_rule():
    job = make_job()
    job.years_required = 5
    assert years_points(job, {"at_least_7": 6}) == 0


def test_senior_is_above_a_junior():
    assert effective_seniority("Data Analyst Senior", "match", 1) == "under"


def test_senior_stays_fine_for_four_years():
    assert effective_seniority("Senior Data Engineer", "under", 4) == "match"


def test_senior_with_unknown_experience_is_unchanged():
    assert effective_seniority("Senior Data Engineer", "match", 0) == "match"


def test_a_senior_mission_drops_for_a_one_year_profile():
    job = make_job(title="Data Scientist Senior")
    job.years_required = 5
    result = ScoreResult(growth=100, passion=100, stack=100, summary="",
                         language_required="fr", seniority_fit="match")
    prefs = PreferenceConfig(years_experience=1)
    total, lines = assemble_lines(job, result, None, None,
                                  {"growth": 1, "stack": 1, "passion": 1},
                                  {"under": 8}, {}, prefs=prefs)
    assert dict(lines)["seniority"] == -8
    assert dict(lines)["years"] == -24
    assert total == 68


def test_a_senior_title_without_a_number_reads_five_years_for_a_junior():
    job = make_job(title="Data Analyst Senior – Supply Chain")
    job.years_required = None
    assert years_points(job, {}, years_experience=1) == 24
    assert years_points(job, {}, years_experience=4) == 0


def test_a_plain_title_without_a_number_still_costs_nothing():
    job = make_job(title="Data Analyst")
    job.years_required = None
    assert years_points(job, {}, years_experience=1) == 0
