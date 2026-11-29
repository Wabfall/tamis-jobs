"""The two tracks, the employer rating, remote and housing.

Four things the score knew and did not use — a field entered by hand for 156
companies, a daily rate collected then thrown away, an ignored city of
residence, a housing axis that punished not moving.
"""

import pytest

from src.config import CityCost, FinanceConfig
from src.llm import ScoreResult
from src.scorer import (annual_gross_eur, apply_score, cost_city,
                        estimate_net_delta, housing_difficulty_for, is_mission,
                        tier_points)
from tests.conftest import make_job


@pytest.fixture
def finance():
    return FinanceConfig(
        current_net_monthly=2700,
        baseline_city="barcelona",
        cities={
            "barcelona": CityCost(rent=1150, living=700, tax_rate=0.22,
                                  housing_difficulty=5, housing_note="Jungle."),
            "paris": CityCost(rent=1300, living=800, tax_rate=0.23,
                              housing_difficulty=4, housing_note="Encadre."),
            "nantes": CityCost(rent=700, living=650, tax_rate=0.23,
                               housing_difficulty=2, housing_note="Accessible."),
            "zurich": CityCost(rent=2200, living=1200, tax_rate=0.16,
                               housing_difficulty=4, housing_note="Cher."),
        },
        currency_to_eur={"EUR": 1.0, "CHF": 1.06},
        freelance_billable_days=200,
        freelance_charge_rate=0.45,
    )


WEIGHTS = {"growth": 32, "stack": 34, "passion": 18, "money": 12, "housing": 4}
TIERS = {"S": 8, "A": 3, "B": 0, "C": 0}


def _result(**kw):
    base = dict(growth=70, passion=0, stack=70, summary="", risks=[],
                language_required="en", seniority_fit="match")
    base.update(kw)
    return ScoreResult(**base)


class TestFreelanceMoney:
    """The daily rate was collected, stored — and never read."""

    def test_a_day_rate_produces_a_disposable_income(self, finance):
        job = make_job(location="Paris, France", contract="contractor",
                       tjm_min=600, tjm_max=600, currency="EUR")
        assert estimate_net_delta(job, finance) is not None

    def test_a_better_rate_scores_better(self, finance):
        """A contract at 700 EUR/day and one at 300 got the same score."""
        rich = make_job(url="https://x/1", location="Paris, France",
                         contract="contractor", tjm_min=700, currency="EUR")
        poor = make_job(url="https://x/2", location="Paris, France",
                          contract="contractor", tjm_min=300, currency="EUR")
        for job in (rich, poor):
            apply_score(job, _result(), finance, WEIGHTS, tier_bonus=TIERS)

        assert rich.score_money is not None
        assert rich.score_money > poor.score_money
        assert rich.score > poor.score

    def test_charges_are_taken_off_the_revenue(self, finance):
        """600 EUR/day is not 120,000 EUR net."""
        job = make_job(contract="contractor", tjm_min=600, currency="EUR")
        gross, rate = annual_gross_eur(job, finance)
        assert gross == 120_000
        assert rate == 0.45

    def test_a_mission_is_recognised_without_a_declared_contract(self):
        assert is_mission(make_job(tjm_min=500))
        assert not is_mission(make_job(salary_min=55000))

    def test_a_mission_keeps_its_rate_instead_of_an_invented_salary(self, finance):
        """Pasting an annual estimate onto a contract would count twice."""
        job = make_job(contract="contractor", tjm_min=600, currency="EUR")
        apply_score(job, _result(salary_min_eur=70000), finance, WEIGHTS)
        assert job.salary_min is None
        assert job.salary_is_estimated is False


class TestEmployerTier:
    """156 companies rated by hand, guarded by a test — and read by nobody."""

    def test_a_prestigious_employer_gains_points(self, finance):
        modest = make_job(url="https://x/1", tier="C")
        famous = make_job(url="https://x/2", tier="S")
        for job in (modest, famous):
            apply_score(job, _result(), finance, WEIGHTS, tier_bonus=TIERS)
        assert famous.score - modest.score == 8

    def test_a_mission_gains_nothing_from_the_intermediary(self):
        """On a contract one puts the contract on one's CV, not the
        intermediary."""
        job = make_job(tier="S", contract="contractor", tjm_min=600)
        assert tier_points(job, TIERS) == 0

    def test_an_unrated_entry_is_never_rewarded_by_its_silence(self):
        assert tier_points(make_job(), TIERS) == 0

    def test_the_total_never_exceeds_one_hundred(self, finance):
        job = make_job(tier="S")
        apply_score(job, _result(growth=100, passion=100, stack=100),
                    finance, WEIGHTS, tier_bonus=TIERS)
        assert job.score == 100


class TestRemoteResidence:
    def test_a_remote_job_uses_an_explicit_residence(self, finance):
        finance.remote_residence_city = "barcelona"
        assert cost_city(make_job(location="Zurich, Switzerland", remote=True),
                         finance) is finance.cities["barcelona"]

    def test_an_onsite_job_keeps_its_own_city(self, finance):
        assert cost_city(make_job(location="Nantes, France"),
                         finance) is finance.cities["nantes"]

    def test_remote_beats_the_same_pay_in_an_expensive_city(self, finance):
        finance.remote_residence_city = "nantes"
        on_site = make_job(url="https://x/1", location="Zurich, Switzerland",
                             salary_min=90000, currency="EUR")
        a_distance = make_job(url="https://x/2", location="Zurich, Switzerland",
                              salary_min=90000, currency="EUR", remote=True)
        assert (estimate_net_delta(a_distance, finance)
                > estimate_net_delta(on_site, finance))

    def test_an_unselected_residence_does_not_invent_costs(self, finance):
        job = make_job(location="Zurich", remote=True, salary_min=90000)
        assert cost_city(job, finance) is None
        assert estimate_net_delta(job, finance) is None

    def test_hybrid_uses_the_job_city_even_with_the_legacy_remote_flag(self, finance):
        job = make_job(location="Paris, France", remote=True, work_mode="hybrid")
        assert cost_city(job, finance) is finance.cities["paris"]
        assert housing_difficulty_for(job, finance)[0] == 4

    def test_remote_can_involve_relocation(self, finance):
        finance.remote_residence_city = "nantes"
        job = make_job(location="Paris, France", remote=True)
        assert housing_difficulty_for(job, finance)[0] == 2


class TestHousingOnlyWhenHeMoves:
    def test_the_city_he_already_lives_in_has_no_hunt(self, finance):
        """Rating Barcelona 0/100 punished the only city with nothing to look
        for."""
        difficulty, _ = housing_difficulty_for(
            make_job(location="Barcelona, Spain"), finance)
        assert difficulty is None

    def test_a_remote_job_implies_no_move(self, finance):
        difficulty, _ = housing_difficulty_for(
            make_job(location="Paris, France", remote=True), finance)
        assert difficulty is None

    def test_a_real_move_still_carries_its_difficulty(self, finance):
        difficulty, note = housing_difficulty_for(
            make_job(location="Paris, France"), finance)
        assert difficulty == 4
        assert note

    def test_the_dropped_axis_gives_its_weight_back(self, finance):
        """The axis is removed, not set to zero: its weight goes back to the
        others."""
        at_home = make_job(url="https://x/1", location="Barcelona, Spain")
        elsewhere = make_job(url="https://x/2", location="Paris, France")
        for job in (at_home, elsewhere):
            apply_score(job, _result(), finance, WEIGHTS)
        assert at_home.score_housing is None
        assert at_home.score >= elsewhere.score


class TestImplausibleSalaryIsRefused:
    def test_a_monthly_figure_read_as_annual_does_not_sink_the_job(self, finance):
        """The only place where a wrong amount moves a score was the only one
        without a plausibility bound."""
        job = make_job(location="Paris, France", salary_min=3800, currency="EUR")
        assert estimate_net_delta(job, finance) is None

    def test_an_hourly_figure_is_refused_too(self, finance):
        job = make_job(location="Paris, France", salary_min=25, currency="EUR")
        assert estimate_net_delta(job, finance) is None
