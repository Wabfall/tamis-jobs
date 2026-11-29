# tests/test_scorer.py
import pytest

from src.config import CityCost, FinanceConfig, SearchConfig
from src.llm import ScoreResult
from src.scorer import (apply_score, estimate_net_delta, housing_score,
                        money_score, rescore, weighted_score)
from tests.conftest import make_job


@pytest.fixture
def finance():
    return FinanceConfig(
        current_net_monthly=2400,
        baseline_city="barcelona",
        cities={
            "barcelona": CityCost(rent=1150, living=700, tax_rate=0.22,
                                  housing_difficulty=5,
                                  housing_note="Agences opaques, visites de groupe."),
            "amsterdam": CityCost(rent=1800, living=850, tax_rate=0.28,
                                  housing_difficulty=5, housing_note="Vacance nulle."),
            "valencia": CityCost(rent=850, living=620, tax_rate=0.22,
                                 housing_difficulty=4, housing_note="Se tend vite."),
            "vienna": CityCost(rent=1000, living=720, tax_rate=0.32,
                               housing_difficulty=2, housing_note="Parc social important."),
        },
        currency_to_eur={"EUR": 1.0, "GBP": 1.17, "USD": 0.92},
    )


@pytest.fixture
def search():
    return SearchConfig(
        alert_threshold=80, digest_threshold=55, digest_size=5, max_age_days=45,
        countries=["ES", "NL"],
        weights={"growth": 30, "stack": 32, "passion": 18,
                 "money": 12, "housing": 8},
        seniority_penalty={"under": 8, "match": 0, "over": 20},
        data_signals=["data", "analytics"], role_signals=["engineer"],
        titles_exclude=[], company_blacklist=[],
    )


def test_baseline_city_at_current_salary_has_no_delta(finance):
    job = make_job(location="Barcelona, Spain", salary_min=36923, salary_max=36923,
                   currency="EUR")
    # 36923 gross * (1 - 0.22) / 12 ≈ 2400 net, exactly the current situation.
    assert abs(estimate_net_delta(job, finance)) <= 15


def test_higher_gross_in_a_pricier_city_can_be_a_loss(finance):
    job = make_job(location="Amsterdam, Netherlands", salary_min=55000,
                   salary_max=55000, currency="EUR")
    # Net ≈ 3300, minus 1800 rent and 850 living costs = 650 available, against
    # 550 in Barcelona: modest real gain despite +18k gross.
    delta = estimate_net_delta(job, finance)
    assert -200 < delta < 300


def test_cheaper_city_amplifies_a_modest_salary(finance):
    job = make_job(location="Valencia, Spain", salary_min=45000, salary_max=45000,
                   currency="EUR")
    assert estimate_net_delta(job, finance) > 300


def test_returns_none_without_a_salary(finance):
    assert estimate_net_delta(make_job(salary_min=None), finance) is None


def test_returns_none_for_an_unknown_city(finance):
    job = make_job(location="Reykjavik, Iceland", salary_min=50000, currency="EUR")
    assert estimate_net_delta(job, finance) is None


def test_uses_the_midpoint_of_a_salary_range(finance):
    wide = make_job(location="Valencia, Spain", salary_min=40000, salary_max=50000,
                    currency="EUR")
    exact = make_job(location="Valencia, Spain", salary_min=45000, salary_max=45000,
                     currency="EUR")
    assert estimate_net_delta(wide, finance) == estimate_net_delta(exact, finance)


def test_money_score_is_unknown_not_neutral():
    """None, not 50: missing data must not pass itself off as an average value,
    or it weighs in the score without saying anything."""
    assert money_score(None) is None


def test_money_score_rises_with_the_delta():
    assert money_score(0) == 50
    assert money_score(500) > 50
    assert money_score(-500) < 50


def test_money_score_stays_within_bounds():
    assert money_score(100000) == 100
    assert money_score(-100000) == 0


def test_weighted_score_combines_every_known_axis(search):
    result = ScoreResult(growth=80, passion=60, stack=100, summary="", risks=[],
                         language_required="en", seniority_fit="match")
    # 80*30 + 60*18 + 100*32 + 50*12 + 25*8 = 2400+1080+3200+600+200 = 7480
    assert weighted_score(result, money=50, weights=search.weights,
                          housing=25) == 75


def test_weighted_score_is_an_integer_between_zero_and_hundred(search):
    result = ScoreResult(growth=100, passion=100, stack=100, summary="", risks=[],
                         language_required="en", seniority_fit="match")
    assert weighted_score(result, money=100, weights=search.weights) == 100


def test_unknown_money_is_excluded_rather_than_scored_neutral(search):
    """Almost no ATS posts a salary. Scoring the unknown as a flat 50 would
    make a quarter of every score a constant that separates nothing."""
    result = ScoreResult(growth=80, passion=60, stack=100, summary="", risks=[],
                         language_required="en", seniority_fit="match")

    # 80*30 + 60*20 + 100*35 = 2400 + 1200 + 3500 = 7100, over 85 of weight
    assert weighted_score(result, money=None, weights=search.weights) == 84


def test_known_money_still_counts(search):
    result = ScoreResult(growth=80, passion=60, stack=100, summary="", risks=[],
                         language_required="en", seniority_fit="match")

    with_money = weighted_score(result, money=100, weights=search.weights)
    without = weighted_score(result, money=None, weights=search.weights)
    assert with_money > without


def test_apply_score_passes_none_when_delta_is_unknown(finance, search):
    job = make_job(salary_min=None)
    result = ScoreResult(growth=50, passion=50, stack=50, summary="", risks=[],
                         language_required="en", seniority_fit="match")

    apply_score(job, result, finance, search.weights)

    assert job.net_delta_eur is None
    assert job.score_money is None
    assert job.score == 50


def test_housing_score_falls_with_difficulty():
    assert housing_score(1) == 100
    assert housing_score(3) == 50
    assert housing_score(5) == 0


def test_housing_score_is_neutral_for_an_unknown_city():
    assert housing_score(None) is None


def test_estimated_salary_is_used_when_the_posting_is_silent(finance, search):
    job = make_job(location="Valencia, Spain", salary_min=None, salary_max=None)
    result = ScoreResult(growth=50, passion=50, stack=50, summary="", risks=[],
                         language_required="en", seniority_fit="match",
                         salary_min_eur=45000, salary_max_eur=45000,
                         salary_confidence="medium")

    apply_score(job, result, finance, search.weights)

    assert job.salary_is_estimated is True
    assert job.salary_confidence == "medium"
    assert job.net_delta_eur is not None


def test_published_salary_wins_over_the_estimate(finance, search):
    job = make_job(location="Valencia, Spain", salary_min=60000, salary_max=60000)
    result = ScoreResult(growth=50, passion=50, stack=50, summary="", risks=[],
                         language_required="en", seniority_fit="match",
                         salary_min_eur=30000, salary_max_eur=30000,
                         salary_confidence="low")

    apply_score(job, result, finance, search.weights)

    assert job.salary_is_estimated is False
    assert job.salary_min == 60000


def test_housing_difficulty_reaches_the_job(finance, search):
    """A city where one will have to find housing carries its difficulty up to
    the job."""
    job = make_job(location="Amsterdam, Netherlands")
    result = ScoreResult(growth=50, passion=50, stack=50, summary="", risks=[],
                         language_required="en", seniority_fit="match")

    apply_score(job, result, finance, search.weights)

    assert job.housing_difficulty == 5
    assert job.score_housing == 0
    assert job.housing_note


def test_a_brutal_housing_market_costs_points(finance, search):
    """Same job, same pay: the easier city must win."""
    result = ScoreResult(growth=50, passion=50, stack=50, summary="", risks=[],
                         language_required="en", seniority_fit="match")

    hard = make_job(url="https://a", location="Barcelona, Spain")
    easy = make_job(url="https://b", location="Vienna, Austria")
    apply_score(hard, result, finance, search.weights)
    apply_score(easy, result, finance, search.weights)

    assert easy.score > hard.score


def test_a_pound_is_not_a_euro(finance, search):
    """estimate_net_delta read every currency as euros: 84500 GBP was worth
    84500 EUR, i.e. 17 percent of invented purchasing power."""
    delivered = make_job(url="https://a", location="Valencia, Spain",
                      salary_min=50000, salary_max=50000, currency="GBP")
    euros = make_job(url="https://b", location="Valencia, Spain",
                     salary_min=50000, salary_max=50000, currency="EUR")

    assert estimate_net_delta(delivered, finance) > estimate_net_delta(euros, finance)


def test_dollars_are_converted_downwards(finance):
    dollars = make_job(location="Valencia, Spain", salary_min=50000,
                       salary_max=50000, currency="USD")
    euros = make_job(url="https://b", location="Valencia, Spain",
                     salary_min=50000, salary_max=50000, currency="EUR")

    assert estimate_net_delta(dollars, finance) < estimate_net_delta(euros, finance)


def test_missing_currency_is_assumed_to_be_euros(finance):
    no_currency = make_job(location="Valencia, Spain", salary_min=50000,
                    salary_max=50000, currency=None)
    assert estimate_net_delta(no_currency, finance) is not None


def test_an_unknown_currency_is_refused_rather_than_guessed(finance):
    exotic = make_job(location="Valencia, Spain", salary_min=50000,
                        salary_max=50000, currency="JPY")
    assert estimate_net_delta(exotic, finance) is None


def _result(fit):
    return ScoreResult(growth=70, passion=50, stack=70, summary="", risks=[],
                       language_required="en", seniority_fit=fit)


def test_a_calibrated_posting_keeps_its_score(finance, search):
    job = make_job()
    apply_score(job, _result("match"), finance, search.weights,
                seniority_penalty=search.seniority_penalty)
    reference = job.score

    stretch = make_job(url="https://b")
    apply_score(stretch, _result("under"), finance, search.weights,
                seniority_penalty=search.seniority_penalty)

    assert stretch.score < reference


def test_a_posting_below_his_level_is_penalised_hardest(finance, search):
    """A position below his level does not make him grow: it is worse than a
    slightly too ambitious position, which remains an opportunity."""
    stretch, below = make_job(url="https://a"), make_job(url="https://b")
    apply_score(stretch, _result("under"), finance, search.weights,
                seniority_penalty=search.seniority_penalty)
    apply_score(below, _result("over"), finance, search.weights,
                seniority_penalty=search.seniority_penalty)

    assert below.score < stretch.score


def test_seniority_penalty_never_pushes_the_score_below_zero(finance, search):
    job = make_job()
    weak = ScoreResult(growth=0, passion=0, stack=0, summary="", risks=[],
                         language_required="en", seniority_fit="over")
    apply_score(job, weak, finance, search.weights,
                seniority_penalty=search.seniority_penalty)

    assert job.score == 0


def test_seniority_fit_reaches_the_job(finance, search):
    job = make_job()
    apply_score(job, _result("under"), finance, search.weights,
                seniority_penalty=search.seniority_penalty)
    assert job.seniority_fit == "under"


# --- rescore -----------------------------------------------------------------


def _scored_job(**kwargs):
    job = make_job(**kwargs)
    job.score_growth = 70
    job.score_passion = 0
    job.score_stack = 80
    job.seniority_fit = "match"
    job.score = 1
    return job


def test_rescore_recomputes_the_total_from_the_stored_axes(finance, search):
    job = _scored_job()
    assert rescore(job, finance, search.weights, search.seniority_penalty) == \
        weighted_score(
            ScoreResult(growth=70, passion=0, stack=80, summary="",
                        language_required="en", seniority_fit="match"),
            None, search.weights, None)


def test_rescore_follows_a_change_of_weights(finance, search):
    job = _scored_job()
    before = rescore(job, finance, search.weights, search.seniority_penalty)

    heavy_passion = {"growth": 20, "stack": 20, "passion": 50,
                      "money": 5, "housing": 5}
    after = rescore(job, finance, heavy_passion, search.seniority_penalty)

    assert after < before  # passion is 0 on this job


def test_rescore_leaves_the_model_s_output_untouched(finance, search):
    """A weight change must rewrite nothing of what was paid for."""
    job = _scored_job(summary="Pipeline d'écoutes.")
    job.salary_estimate_min = 55000
    job.salary_estimate_max = 70000
    job.missing_skills = ["Airflow"]

    rescore(job, finance, search.weights, search.seniority_penalty)

    assert job.score_growth == 70
    assert job.score_stack == 80
    assert job.summary == "Pipeline d'écoutes."
    assert job.salary_estimate_min == 55000
    assert job.missing_skills == ["Airflow"]


def test_rescore_applies_the_seniority_penalty(finance, search):
    job = _scored_job()
    job.seniority_fit = "over"

    penalised = rescore(job, finance, search.weights, search.seniority_penalty)
    job.seniority_fit = "match"
    neutral = rescore(job, finance, search.weights, search.seniority_penalty)

    assert neutral - penalised == search.seniority_penalty["over"]


def test_rescore_picks_up_a_change_in_the_cost_table(finance, search):
    """Disposable income depends on finance.cities: correcting it must show."""
    job = _scored_job(location="Valencia, Spain", salary_min=60000,
                      salary_max=60000, currency="EUR")
    before = rescore(job, finance, search.weights, search.seniority_penalty)

    finance.cities["valencia"].rent = 2000
    after = rescore(job, finance, search.weights, search.seniority_penalty)

    assert after < before


def test_rescore_refuses_a_job_that_was_never_scored(finance, search):
    job = make_job()
    assert rescore(job, finance, search.weights, search.seniority_penalty) is None


@pytest.fixture
def prefs_completes():
    from src.config import PreferenceConfig
    return PreferenceConfig(
        region_bonus={"grand_ouest": 18, "province": 5, "idf": 0, "remote": 0},
        title_penalty={"senior": 8},
        paris_tier_ladder={"S": 0, "A": 8, "B": 12, "C": 15},
        role_penalty={"data_eng": 0, "autre": 0, "ops": 22, "analyse": 22,
                      "science": 22, "gouvernance": 22, "produit": 22},
        years_required_penalty={"at_least_7": 6, "at_least_9": 15},
        onsite_days_penalty={3: 4, 4: 8, 5: 12},
        grand_ouest_ceiling=100,
    )


def _annotated(family="data_eng", days=None, years=None, growth=70, stack=70):
    """A model result carrying the three annotations.

    They travel in the `ScoreResult` and not on the job: on a fresh job, the
    family, the years and the days only exist in the model's answer, and
    `apply_score` copies them before assembling. Setting them on the Job before
    the call would test nothing — the copy would overwrite them.
    """
    return ScoreResult(growth=growth, passion=0, stack=stack, summary="",
                       language_required="fr", seniority_fit="match",
                       role_family=family, years_required=years,
                       onsite_days_per_week=days)


def test_an_off_target_family_loses_the_full_penalty(finance, search, prefs_completes):
    """Two identical jobs except for the family: 22 points apart."""
    data = make_job(title="Data Engineer", location="Lyon, France")
    apply_score(data, _annotated("data_eng", growth=75, stack=85), finance,
                search.weights, prefs=prefs_completes)

    ops = make_job(title="Data Engineer", location="Lyon, France",
                   url="https://example.com/ops")
    apply_score(ops, _annotated("ops", growth=75, stack=85), finance,
                search.weights, prefs=prefs_completes)

    assert data.score - ops.score == 22


def test_the_days_on_site_supersede_the_declared_mode(finance, search, prefs_completes):
    """The presence penalty is never counted twice.

    `work_mode_penalty` takes 12 off for a declared "onsite"; the days scale
    takes 12 off for five days. A job carrying both must only lose 12.
    """
    modes = {"onsite": 12, "hybrid": 0, "remote": 0}
    job = make_job(location="Lyon, France", work_mode="onsite")
    apply_score(job, _annotated(days=5), finance, search.weights,
                work_mode_penalty=modes, prefs=prefs_completes)

    witness = make_job(location="Lyon, France", url="https://example.com/temoin")
    apply_score(witness, _annotated(), finance, search.weights,
                work_mode_penalty=modes, prefs=prefs_completes)

    assert witness.score - job.score == 12


def test_the_grand_ouest_ceiling_overrides_everything(finance, search, prefs_completes):
    """The ceiling overrides the total, it does not add to it.

    A Nantes job at a tier-A employer on a data position is worth 100 whatever
    its axes — that is what the preference asks for.
    """
    job = make_job(location="Nantes, France", tier="A")
    apply_score(job, _annotated("data_eng", growth=30, stack=30), finance,
                search.weights, prefs=prefs_completes)

    assert job.score == 100


def test_the_ceiling_spares_no_off_target_family(finance, search, prefs_completes):
    """A Nantes Data Scientist at a tier-A employer is not worth 100."""
    job = make_job(location="Nantes, France", tier="A")
    apply_score(job, _annotated("science", growth=75, stack=75), finance,
                search.weights, prefs=prefs_completes)

    assert job.score < 100


def test_the_years_required_cost_points(finance, search, prefs_completes):
    """Ten years required cost the top step, four cost nothing."""
    ten = make_job(location="Lyon, France")
    apply_score(ten, _annotated(years=10), finance, search.weights,
                prefs=prefs_completes)

    four = make_job(location="Lyon, France", url="https://example.com/4ans")
    apply_score(four, _annotated(years=4), finance, search.weights,
                prefs=prefs_completes)

    assert four.score - ten.score == 15


def test_apply_score_writes_the_three_annotations(finance, search):
    """Without this copy, the fields would never be saved.

    `save` reads the Job, not the ScoreResult: a field that stays in the
    model's result never reaches the database.
    """
    outcome = ScoreResult(growth=70, passion=0, stack=70, summary="",
                           language_required="fr", seniority_fit="match",
                           role_family="ops", years_required=10,
                           onsite_days_per_week=5)
    job = make_job()
    apply_score(job, outcome, finance, search.weights)

    assert job.role_family == "ops"
    assert job.years_required == 10
    assert job.onsite_days_per_week == 5


def test_a_posting_without_prefs_keeps_its_score(finance, search):
    """Calls that do not pass `prefs` must return exactly the same.

    That is what keeps the tests' 33 call sites correct.
    """
    outcome = ScoreResult(growth=70, passion=0, stack=70, summary="",
                           language_required="fr", seniority_fit="match",
                           role_family="ops", years_required=10)
    job = make_job(location="Lyon, France")
    apply_score(job, outcome, finance, search.weights)
    without_prefs = job.score

    witness = make_job(location="Lyon, France", url="https://example.com/t2")
    apply_score(witness, ScoreResult(growth=70, passion=0, stack=70, summary="",
                                    language_required="fr",
                                    seniority_fit="match"),
                finance, search.weights)

    assert without_prefs == witness.score
