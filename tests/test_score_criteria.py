"""The score follows the criteria it announces.

Measured on 2026-09-15 on the production database: a one-month contract rated
66, a contract without a rate at the top and alerted, 1064 jobs out of 1095
rated "C" for lack of a board, 43 % of jobs judged too ambitious on the
strength of "three years of experience", and nothing to tell an on-site
position apart.
"""

from datetime import datetime, timedelta, timezone

import pytest

from src.config import (CityCost, CompanyRef, Employer, FinanceConfig,
                        PreferenceConfig)
from src.database import Database
from src.employers import EmployerTiers
from src.llm import ScoreResult
from src.scorer import (apply_score, effective_seniority, mission_penalty,
                        rescore, work_mode_points)
from src.workmode import HYBRID, ONSITE, REMOTE, detect_work_mode
from tests.conftest import make_job

TERMS = {"min_tjm": 400, "min_months": 8, "low_tjm_penalty": 15,
         "short_penalty": 15, "unknown_tjm_penalty": 6}
MODES = {"onsite": 12, "hybrid": 0, "remote": 0}
WEIGHTS = {"growth": 32, "stack": 34, "passion": 18, "money": 12, "housing": 4}
SENIORITY = {"under": 12, "match": 0, "over": 20}


def _mission(**kwargs):
    job = make_job(source="freework", **kwargs)
    job.contract = "contractor"
    return job


# --- contracts ---------------------------------------------------------------

def test_a_mission_within_its_terms_costs_nothing():
    job = _mission()
    job.tjm_min, job.tjm_max, job.duration_months = 450, 550, 12
    assert mission_penalty(job, TERMS) == 0


def test_a_short_mission_recedes():
    job = _mission()
    job.tjm_min, job.duration_months = 500, 1
    assert mission_penalty(job, TERMS) == 15


def test_a_low_rate_and_short_mission_pays_twice():
    job = _mission()
    job.tjm_max, job.duration_months = 350, 6
    assert mission_penalty(job, TERMS) == 30


def test_the_rate_floor_reads_the_middle_of_the_range():
    job = _mission()
    job.tjm_min, job.tjm_max, job.duration_months = 350, 420, 10
    assert mission_penalty(job, TERMS) == 15


def test_a_mission_without_a_rate_no_longer_leads_blind():
    job = _mission()
    job.duration_months = 12
    assert mission_penalty(job, TERMS) == 6


def test_an_unknown_duration_is_not_a_short_one():
    job = _mission()
    job.tjm_min = 500
    assert mission_penalty(job, TERMS) == 0


def test_mission_terms_never_touch_a_permanent_job():
    assert mission_penalty(make_job(), TERMS) == 0


# --- seniority ---------------------------------------------------------------

@pytest.mark.parametrize("title, model, expected", [
    ("Senior Data Platform Engineer", "under", "match"),
    ("Data Engineer confirmé", "under", "match"),
    ("Staff Analytics Engineer", "match", "under"),
    ("Lead Data Engineer", "match", "under"),
    ("Data Architect", "match", "under"),
    ("Data Engineer", "under", "under"),
    ("Data Engineer", "over", "over"),
    ("Senior Data Engineer", "over", "over"),
    # "Leading" is not "lead": the title is read word by word.
    ("Data Engineer - Leading marketplace", "match", "match"),
])
def test_the_title_settles_the_clear_seniority_cases(title, model, expected):
    assert effective_seniority(title, model) == expected


# --- work mode ---------------------------------------------------------------

def test_a_declared_mode_wins_over_the_text():
    job = make_job(description="Full remote possible")
    job.work_mode = HYBRID
    assert detect_work_mode(job) == HYBRID


@pytest.mark.parametrize("text, expected", [
    ("Poste 100% sur site à Boulogne.", ONSITE),
    ("Pas de télétravail possible.", ONSITE),
    ("2 jours de télétravail par semaine.", HYBRID),
    ("Hybrid working from our Paris office.", HYBRID),
    ("Poste en full remote.", REMOTE),
    ("Python, dbt, BigQuery.", None),
])
def test_the_mode_is_read_from_the_text(text, expected):
    assert detect_work_mode(make_job(description=text)) == expected


def test_onsite_costs_points_and_unknown_does_not():
    assert work_mode_points(make_job(description="100 % présentiel"), MODES) == 12
    assert work_mode_points(make_job(description="Python."), MODES) == 0


# --- assembly ----------------------------------------------------------------

@pytest.fixture
def finance():
    return FinanceConfig(
        current_net_monthly=2700, baseline_city="barcelona",
        cities={"barcelona": CityCost(rent=1150, living=700, tax_rate=0.22)},
    )


def _result(fit="match"):
    return ScoreResult(growth=80, passion=0, stack=90, summary="", risks=[],
                       language_required="fr", seniority_fit=fit)


def test_penalties_reach_the_assembled_score(finance):
    free = make_job(location="Nowhere")
    apply_score(free, _result(), finance, WEIGHTS, None, SENIORITY, None,
                TERMS, MODES)

    short = _mission(location="Nowhere")
    short.tjm_min, short.duration_months = 500, 2
    apply_score(short, _result(), finance, WEIGHTS, None, SENIORITY, None,
                TERMS, MODES)

    onsite = make_job(location="Nowhere", description="100% sur site.")
    apply_score(onsite, _result(), finance, WEIGHTS, None, SENIORITY, None,
                TERMS, MODES)

    assert free.score - onsite.score == 12
    assert short.score < free.score


# --- employer rating ---------------------------------------------------------

@pytest.fixture
def tiers():
    class Cfg:
        companies = [CompanyRef(ats="smartrecruiters", board="Believe",
                                theme="music", tier="A"),
                     CompanyRef(ats="greenhouse", board="backmarket",
                                theme="data", tier="B"),
                     CompanyRef(ats="greenhouse", board="psg", theme="football",
                                tier="A", names=["Paris Saint-Germain"])]
        html_sites = []
        employers = [Employer(name="Deezer", tier="A"),
                     Employer(name="beIN Sports", tier="A"),
                     Employer(name="L'Equipe", tier="A"),
                     Employer(name="Apple", tier="S")]
    return EmployerTiers.from_config(Cfg())


@pytest.mark.parametrize("company, expected", [
    ("Deezer", "A"),
    ("beIN SPORTS France", "A"),
    ("L'EQUIPE", "A"),
    ("Believe", "A"),
    ("Back Market", "B"),
    ("Paris Saint-Germain", "A"),
    ("Apple", "S"),
    ("Pineapple Studio", None),
    ("Ternair", None),
])
def test_the_tier_is_found_by_name(tiers, company, expected):
    assert tiers.resolve(company) == expected


def test_an_aggregator_offer_gets_the_employer_tier(tiers):
    job = make_job(source="wttj", company="Deezer")
    assert tiers.tier_for(job) == "A"


def test_a_configured_board_keeps_the_tier_of_its_line(tiers):
    job = make_job(source="greenhouse", company="Deezer")
    job.tier = "B"
    assert tiers.tier_for(job) == "B"


async def test_the_collection_cycle_stamps_the_tier_by_name(tmp_path, tiers):
    from src.main import run_collect_cycle
    from tests.test_cycle import (StubLLM, StubNotifier, StubSource,
                                  high_score)
    from tests.test_source_health import _cycle_config

    db = Database(str(tmp_path / "t.db"))
    search, finance = _cycle_config()
    job = make_job(source="wttj", company="Deezer", title="Data Engineer",
                   url="https://wttj/deezer/1")
    await run_collect_cycle([StubSource("wttj", [job])], db, StubNotifier(),
                            StubLLM(high_score()), search, finance, {},
                            paused=True, employer_tiers=tiers)

    assert db.get_by_id(job.id).tier == "A"




# --- age of aggregator jobs --------------------------------------------------

def test_an_aggregator_offer_older_than_two_weeks_leaves_top(tmp_path):
    db = Database(str(tmp_path / "t.db"), listing_max_days=14)
    old = make_job(source="jobspy", url="https://linkedin.com/jobs/1")
    old.first_seen = datetime.now(timezone.utc) - timedelta(days=15)
    fresh = make_job(source="jobspy", url="https://linkedin.com/jobs/2")
    for job in (old, fresh):
        job.score = 70
        db.save(job, filter_reason=None)

    ids = {job.id for job in db.get_top(limit=10, days=30)}
    assert ids == {fresh.id}


PREFS = PreferenceConfig(
    region_bonus={"grand_ouest": 10, "province": 5, "idf": 0, "remote": 0},
    title_penalty={"senior": 8},
    paris_tier_ladder={"S": 0, "A": 0, "B": 8, "C": 15},
)


def _scored(**kwargs):
    """A job already scored by the model, ready for rescore()."""
    job = make_job(**kwargs)
    job.score_growth = 70
    job.score_stack = 70
    job.score_passion = 0
    job.seniority_fit = "match"
    return job


def test_a_nantes_job_beats_an_identical_paris_one(finance):
    """With identical model axes, the greater west goes ahead of Paris."""
    nantes = _scored(location="Nantes", title="Data Engineer", tier="C")
    paris = _scored(location="Paris", title="Data Engineer", tier="C")

    a = rescore(nantes, finance, WEIGHTS, SENIORITY, {"S": 12, "A": 6},
                TERMS, MODES, prefs=PREFS)
    b = rescore(paris, finance, WEIGHTS, SENIORITY, {"S": 12, "A": 6},
                TERMS, MODES, prefs=PREFS)

    # +10 for the greater west, and 15 less for a Paris tier C.
    assert a - b == 25


def test_a_prestigious_paris_employer_keeps_its_place(finance):
    """The rule targets the run-of-the-mill position, not Paris."""
    mistral = _scored(location="Paris", title="Data Engineer", tier="S")
    any_one = _scored(location="Paris", title="Data Engineer", tier="C")

    a = rescore(mistral, finance, WEIGHTS, SENIORITY, {"S": 12, "A": 6},
                TERMS, MODES, prefs=PREFS)
    b = rescore(any_one, finance, WEIGHTS, SENIORITY, {"S": 12, "A": 6},
                TERMS, MODES, prefs=PREFS)

    # 12 of tier bonus, plus the 15 that tier C pays and S does not.
    assert a - b == 27


def test_without_prefs_the_score_is_exactly_what_it_was(finance):
    """The default enables no rule: the 33 existing calls are safe."""
    job = _scored(location="Paris", title="Senior Data Engineer", tier="C")
    before = rescore(job, finance, WEIGHTS, SENIORITY, {"S": 8, "A": 3}, TERMS, MODES)

    job2 = _scored(location="Paris", title="Senior Data Engineer", tier="C")
    after = rescore(job2, finance, WEIGHTS, SENIORITY, {"S": 8, "A": 3}, TERMS, MODES,
                    prefs=PreferenceConfig())

    assert before == after
