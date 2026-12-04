"""Stage 2: job facts, hard filter and pre-score. Everything is pure here."""
import dataclasses

import pytest

from src.config import PreferenceConfig
from src.llm import Annotation
from src.personal_scoring import apply_annotation
from tests.conftest import make_job
from tests.scoring_fixtures import make_finance, make_sp


def _annotation(**overrides):
    values = dict(
        summary="Pipelines dbt.", language_required="fr",
        role_family="data_eng", years_required=4, onsite_days_per_week=2,
        salary_min_eur=50000, salary_max_eur=60000, salary_confidence="medium",
        sectors=["musique"], technologies=["Python", "dbt"], risks=["astreintes"],
    )
    values.update(overrides)
    return Annotation(**values)


def test_apply_annotation_copies_the_facts_and_no_score():
    job = make_job()

    apply_annotation(job, _annotation(), make_finance())

    assert job.role_family == "data_eng"
    assert job.years_required == 4
    assert job.onsite_days_per_week == 2
    assert job.summary == "Pipelines dbt."
    assert job.risks == ["astreintes"]
    assert job.language_required == "fr"
    assert job.sectors == ["musique"]
    assert job.technologies == ["Python", "dbt"]
    assert job.score is None and job.score_growth is None


def test_the_estimate_fills_a_missing_salary_and_says_so():
    job = make_job()

    apply_annotation(job, _annotation(), make_finance())

    assert (job.salary_min, job.salary_max) == (50000, 60000)
    assert job.salary_is_estimated is True
    assert job.salary_estimate_min == 50000
    # Paris is in the cost table: the monthly delta can be computed.
    assert job.net_delta_eur is not None


def test_a_published_salary_is_never_replaced():
    job = make_job(salary_min=70000, salary_max=80000, currency="EUR")

    apply_annotation(job, _annotation(), make_finance())

    assert (job.salary_min, job.salary_max) == (70000, 80000)
    assert job.salary_is_estimated is False
    assert job.salary_estimate_min == 50000


def test_the_esn_fact_is_computed_once_with_the_configured_names():
    job = make_job(company="Capgemini Engineering")

    apply_annotation(job, _annotation(), make_finance(), esn_names=["capgemini"])

    assert job.esn is True


def test_a_posting_that_is_not_an_esn_says_false_not_none():
    job = make_job()

    apply_annotation(job, _annotation(), make_finance(), esn_names=["capgemini"])

    assert job.esn is False


from src.personal_scoring import hard_filter


def _facts(job, **values):
    for name, value in values.items():
        setattr(job, name, value)
    return job


def test_a_posting_that_meets_every_criterion_passes():
    job = _facts(make_job(), role_family="data_eng", esn=False,
                 language_required="fr")

    assert hard_filter(job, make_sp(languages=["fr", "en"])) is None


def test_an_excluded_family_is_filtered_with_its_name():
    job = _facts(make_job(), role_family="analyse")

    assert hard_filter(job, make_sp(excluded_role_families=["analyse"])) == \
        "famille:analyse"


def test_an_unknown_family_is_never_excluded():
    """None is the stock not yet annotated: a silence excludes nothing."""
    job = _facts(make_job(), role_family=None)

    assert hard_filter(job, make_sp(excluded_role_families=["analyse"])) is None


def test_a_mission_is_filtered_for_a_cdi_only_user():
    job = make_job(contract="contractor")

    assert hard_filter(job, make_sp(contracts=["permanent"])) == \
        "contrat:contractor"


def test_the_form_vocabulary_is_understood_too():
    """Batch 3 translates "cdi" into "permanent"; a caller that does not go
    through `to_scoring` must not exclude everything for all that."""
    job = make_job(contract="permanent")

    assert hard_filter(job, make_sp(contracts=["cdi"])) is None


def test_an_esn_is_filtered_by_contract_kind():
    cdi = _facts(make_job(), esn=True)
    mission = _facts(make_job(contract="contractor"), esn=True)
    sp = make_sp(esn_ok_cdi=False, esn_ok_freelance=False)

    # "esn:permanent": the reason `passes_mandatory_filters` used to set, kept
    # as is so that /reconsider esn keeps naming it.
    assert hard_filter(cdi, sp) == "esn:permanent"
    assert hard_filter(mission, sp) == "esn:contractor"
    assert hard_filter(mission, make_sp(esn_ok_freelance=True)) is None


def test_an_esn_not_yet_computed_falls_back_on_the_text():
    job = _facts(make_job(description="Mission chez l'un de nos clients."),
                 esn=None)

    assert hard_filter(job, make_sp(esn_ok_cdi=False)) == "esn:permanent"


def _zones(*zones, **kwargs):
    """A neutral ScoringPrefs, with these zones."""
    sp = make_sp(**kwargs)
    sp.preferences = dataclasses.replace(sp.preferences, zones=list(zones))
    return sp


@pytest.mark.parametrize("place", ["fr:region:ile-de-france", "fr:city:paris",
                                   "fr:dept:75"])
def test_an_excluded_zone_is_matched_by_region_dept_or_city(place):
    job = make_job(location="Paris, France")

    assert hard_filter(job, _zones({"place": place, "excluded": True})) == \
        f"zone:{place}"


def test_the_most_precise_zone_decides_the_exclusion():
    """France excluded, Nantes wanted: a Nantes job passes."""
    sp = _zones({"place": "fr:country:fr", "excluded": True},
                {"place": "fr:city:nantes", "radius_km": 30})

    assert hard_filter(make_job(location="Saint-Herblain"), sp) is None
    assert hard_filter(make_job(location="Lyon"), sp) == "zone:fr:country:fr"


def test_only_these_zones_drops_the_rest():
    sp = _zones({"place": "fr:region:bretagne"}, zones_only=True)

    assert hard_filter(make_job(location="Brest"), sp) is None
    assert hard_filter(make_job(location="Lyon"), sp) == "zone:hors_zones"
    # A job without a place is not "outside the zones": `remote` decides.
    assert hard_filter(make_job(location="Remote"), sp) is None


def test_a_job_without_a_place_follows_the_remote_choice():
    job = make_job(location="Télétravail")

    assert hard_filter(job, make_sp(remote="refused")) == "zone:remote"
    assert hard_filter(job, make_sp(remote="accepted")) is None


def test_a_language_the_user_does_not_work_in_is_filtered():
    job = _facts(make_job(), language_required="de")

    assert hard_filter(job, make_sp(languages=["fr", "en"])) == "langue:de"


from src.personal_scoring import esn_cdi_tolerated


def test_the_tolerance_is_read_once_from_the_active_accounts(tmp_path,
                                                             monkeypatch):
    from src import personal_scoring
    from src.database import Database
    from tests.scoring_fixtures import saved_owner, saved_user

    db = Database(str(tmp_path / "esn.db"))
    me = saved_owner(db)
    tolerant = saved_user(db, "b@example.com")
    per_account = {me.id: make_sp(esn_ok_cdi=False),
                  tolerant.id: make_sp(esn_ok_cdi=True)}
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: per_account[uid])

    assert esn_cdi_tolerated(db) is True

    per_account[tolerant.id] = make_sp(esn_ok_cdi=False)
    assert esn_cdi_tolerated(db) is False


from src.llm import Refinement
from src.personal_scoring import (approx_growth, approx_passion,
                                  approx_seniority, approx_stack,
                                  compose_refined, personal_finance, prescore,
                                  recompose)


def _data_job(**values):
    job = make_job()
    defaults = dict(role_family="data_eng",
                    technologies=["Python", "dbt", "Airflow"],
                    sectors=["musique"])
    defaults.update(values)
    return _facts(job, **defaults)


def test_growth_rewards_the_wanted_family_and_the_wanted_technologies():
    sp = make_sp()

    assert approx_growth(_data_job(), sp) == 30 + 40 + 10
    assert approx_growth(_data_job(technologies=[]), sp) == 70
    assert approx_growth(_data_job(role_family="ops"), sp) == 30 + 0 + 10
    assert approx_growth(_data_job(role_family=None), sp) == 30 + 20 + 10
    assert approx_growth(_data_job(role_family="autre"), sp) == 30 + 20 + 10


def test_the_wanted_families_are_read_from_the_role_penalty():
    """Batch 3 translates "wanted families" into a 0 penalty: we read them back
    there."""
    sp = make_sp(preferences=PreferenceConfig(
        role_penalty={"data_eng": 22, "science": 0}))

    assert approx_growth(_data_job(role_family="science", technologies=[]), sp) == 70
    assert approx_growth(_data_job(technologies=[]), sp) == 30


def test_growth_is_neutral_on_family_when_the_user_wants_none_in_particular():
    assert approx_growth(_data_job(role_family="ops", technologies=[]),
                         make_sp(preferences=PreferenceConfig())) == 50


def test_the_wanted_technology_bonus_is_capped():
    sp = make_sp(stack_wanted=["a", "b", "c", "d", "e"])
    job = _data_job(technologies=["A", "B", "C", "D", "E"])

    assert approx_growth(job, sp) == 30 + 40 + 30


def test_stack_counts_known_fully_and_wanted_by_half():
    # python and dbt known, airflow wanted: (2 + 0.5) / 3 = 83 %.
    assert approx_stack(_data_job(), make_sp()) == 83
    assert approx_stack(_data_job(technologies=["Scala", "Spark"]), make_sp()) == 0


def test_an_unknown_stack_is_not_a_zero():
    assert approx_stack(_data_job(technologies=[]), make_sp()) == 50
    assert approx_stack(_data_job(technologies=None), make_sp()) == 50


def test_aliases_count_as_the_same_technology():
    job = _data_job(technologies=["Apache Airflow"])

    assert approx_stack(job, make_sp(stack_known=["airflow"])) == 100


def test_passion_is_a_sector_match_weighted_by_importance():
    assert approx_passion(_data_job(), make_sp()) == 80
    assert approx_passion(_data_job(sectors=["finance"]), make_sp()) == 0
    assert approx_passion(_data_job(sectors=None), make_sp()) == 0
    assert approx_passion(_data_job(),
                          make_sp(passion_sectors={"musique": 3})) == 48
    assert approx_passion(_data_job(sectors=["musique", "football"]),
                          make_sp(passion_sectors={"musique": 2,
                                                   "football": 4})) == 64


def test_a_free_word_sector_still_matches_after_folding():
    """Keys typed in the form may carry accents and spaces: "jeu vidéo" must
    find the closed sector "jeu_video"."""
    job = _data_job(sectors=["jeu_video"])

    assert approx_passion(job, make_sp(passion_sectors={"jeu vidéo": 5})) == 80


def test_seniority_is_a_stretch_three_years_beyond_experience():
    sp = make_sp(years_experience=4)

    assert approx_seniority(_data_job(years_required=7), sp) == "under"
    assert approx_seniority(_data_job(years_required=6), sp) == "match"
    assert approx_seniority(_data_job(years_required=None), sp) == "match"
    assert approx_seniority(_data_job(years_required=9),
                            make_sp(years_experience=None)) == "match"
    # 0 is the form's default, i.e. not filled in: no penalty either.
    assert approx_seniority(_data_job(years_required=9),
                            make_sp(years_experience=0)) == "match"


def test_the_prescore_is_assembled_by_the_usual_formula():
    """Neutral scale: the score is the mean of the three axes, (80+83+80)/3."""
    score, axes = prescore(_data_job(), make_sp(), make_finance())

    assert score == 81
    assert axes["growth"] == 80 and axes["stack"] == 83 and axes["passion"] == 80
    assert axes["seniority_fit"] == "match"
    assert "money" in axes and "housing" in axes


def test_the_prescore_uses_the_user_s_penalties():
    sp = make_sp(preferences=PreferenceConfig(
        role_penalty={"data_eng": 0, "ops": 22}))
    data, _ = prescore(_data_job(), sp, make_finance())
    ops, _ = prescore(_data_job(role_family="ops"), sp, make_finance())

    # growth drops from 80 to 40, i.e. 13 points of mean, plus a 22 penalty.
    assert data - ops == 13 + 22


def test_the_paris_ladder_sees_the_approximated_passion():
    """`paris_ladder_points` reads `job.score_passion`: the pre-score must set
    it on the job, otherwise a passion of 80 would pay the ladder."""
    # Same family scale as make_sp(), so that only the ladder varies.
    ladder = PreferenceConfig(role_penalty={"data_eng": 0},
                               paris_tier_ladder={"C": 15})
    finance = make_finance()

    passion, _ = prescore(_data_job(), make_sp(preferences=ladder), finance)
    free_passion, _ = prescore(_data_job(), make_sp(), finance)
    without, _ = prescore(_data_job(sectors=[]), make_sp(preferences=ladder), finance)
    without_custom, _ = prescore(_data_job(sectors=[]), make_sp(), finance)

    assert passion == free_passion
    assert without_custom - without == 15


def test_the_owner_s_personal_finance_is_the_shared_one():
    """Amendment no. 2, point 14: account #1 must see nothing change."""
    finance = make_finance()
    sp = make_sp(current_net_monthly=finance.current_net_monthly,
                 baseline_city=finance.baseline_city,
                 remote_residence_city=finance.remote_residence_city)

    assert personal_finance(finance, sp) == finance
    assert prescore(_data_job(), sp, finance)[0] == 81


def test_another_situation_moves_the_money_axis_not_the_cost_table():
    """An account that earns less and lives elsewhere sees money differently,
    without rents or exchange rates changing."""
    finance = make_finance()
    rich = make_sp(current_net_monthly=4000, baseline_city="barcelona")
    modest = make_sp(current_net_monthly=1500, baseline_city="barcelona")
    job = _data_job(salary_min=60000, salary_max=60000, currency="EUR")

    derive = personal_finance(finance, modest)
    assert derive.cities == finance.cities
    assert derive.currency_to_eur == finance.currency_to_eur
    assert derive.current_net_monthly == 1500

    _, modest_axes = prescore(job, modest, finance)
    _, rich_axes = prescore(job, rich, finance)
    assert modest_axes["money"] > rich_axes["money"]


def test_prescore_leaves_the_posting_untouched():
    job = _data_job()

    prescore(job, make_sp(), make_finance())

    assert job.score is None and job.score_passion is None


def test_a_refinement_replaces_the_approximated_axes():
    sp = make_sp(seniority_penalty={"under": 12})
    _, axes = prescore(_data_job(), sp, make_finance())
    refining = Refinement(growth=90, stack=60, passion=30,
                          seniority_fit="under", missing_skills=["Scala"],
                          risks=["10 ans"])

    score, new_ones = compose_refined(_data_job(), sp, axes, refining)

    assert score == 60 - 12
    assert new_ones["growth"] == 90 and new_ones["seniority_fit"] == "under"
    assert new_ones["missing_skills"] == ["Scala"]
    assert new_ones["money"] == axes["money"]


def test_recompose_keeps_the_llm_axes_under_new_weights():
    axes = {"growth": 90, "stack": 60, "passion": 30, "seniority_fit": "match"}
    sp = make_sp(weights={"growth": 1, "stack": 0, "passion": 0})

    score, new_ones = recompose(_data_job(), sp, make_finance(), axes)

    assert score == 90
    assert new_ones["growth"] == 90


# --- schema v2: countries, excluded words, blocked companies -----------------

def test_a_country_outside_the_users_countries_is_filtered():
    job = make_job(country="ES")

    assert hard_filter(job, make_sp(countries=["FR"])) == "pays:ES"
    assert hard_filter(job, make_sp(countries=["FR", "ES"])) is None


def test_an_unknown_country_or_no_country_list_filters_nothing():
    assert hard_filter(make_job(country=None, remote=True),
                       make_sp(countries=["FR"])) is None
    assert hard_filter(make_job(country="IT"), make_sp(countries=[])) is None


def test_an_excluded_title_word_is_a_whole_word():
    sp = make_sp(title_exclude=["intern", "manager"])

    assert hard_filter(make_job(title="Data Engineering Manager"), sp) == \
        "titre:manager"
    # "intern" does not reject "International".
    assert hard_filter(make_job(title="International Data Engineer"), sp) is None


def test_a_blocked_company_is_filtered_by_whole_words():
    sp = make_sp(companies_blocked=["acme"])

    assert hard_filter(make_job(company="ACME France"), sp) == "entreprise:acme"
    assert hard_filter(make_job(company="Acmeo"), sp) is None


# --- batch 6 of open preferences ---------------------------------------------

from src.personal_scoring import refine_profile
from src.user_prefs import to_scoring, validate


def test_a_liked_company_adds_its_bonus_to_the_prescore():
    sp = make_sp(preferences=PreferenceConfig(
        role_penalty={"data_eng": 0}, companies_liked={"deezer": 7}))
    finance = make_finance()

    liked_one, _ = prescore(_data_job(company="Deezer"), sp, finance)
    other, _ = prescore(_data_job(company="Algolia"), sp, finance)

    assert liked_one - other == 7


def test_a_level_not_aimed_at_lowers_the_prescore():
    sp = make_sp(preferences=PreferenceConfig(
        role_penalty={"data_eng": 0}, levels=["junior", "confirme"],
        level_penalty=12))
    finance = make_finance()

    aimed, _ = prescore(_data_job(title="Data Engineer confirmé"), sp, finance)
    hors, _ = prescore(_data_job(title="Lead Data Engineer"), sp, finance)
    silent, _ = prescore(_data_job(title="Data Engineer", years_required=None),
                       sp, finance)

    assert aimed - hors == 12
    assert silent == aimed


def test_with_zones_paris_is_read_in_the_referential():
    """Saint-Cloud pays the Paris ladder on the preferences path; the
    `region_of` regex ignored it."""
    ladder = dict(role_penalty={"data_eng": 0}, paris_tier_ladder={"C": 15})
    finance = make_finance()
    job = _data_job(location="Saint-Cloud", sectors=[], tier="C")

    zones, _ = prescore(job, make_sp(preferences=PreferenceConfig(
        zones=[], **ladder)), finance)
    regex, _ = prescore(job, make_sp(preferences=PreferenceConfig(**ladder)),
                        finance)

    assert regex - zones == 15


def test_the_form_carries_levels_and_liked_companies_to_the_scorer():
    sp = to_scoring(validate({"levels": ["senior"], "level_penalty": 9,
                              "companies_liked": {"Deezer": 5}}))

    assert sp.preferences.levels == ["senior"]
    assert sp.preferences.level_penalty == 9
    assert sp.preferences.companies_liked == {"deezer": 5}


def test_the_refine_profile_adds_what_the_form_declares():
    sp = make_sp(preferences=PreferenceConfig(
        levels=["senior"], companies_liked={"deezer": 5}),
        passion_sectors={"musique": 5, "football": 3, "jeu_video": 0})

    profile = refine_profile(sp)

    assert profile.startswith("PROFIL DE TEST\n\n")
    assert "musique (5/5), football (3/5)" in profile
    assert "jeu_video" not in profile
    assert "Target levels: senior" in profile
    assert "Liked companies: deezer" in profile


def test_the_refine_profile_is_the_free_text_when_nothing_is_declared():
    sp = make_sp(passion_sectors={}, stack_known=[], stack_wanted=[], years_experience=0)
    assert refine_profile(sp) == "PROFIL DE TEST"
    assert refine_profile(make_sp(passion_sectors={}, stack_known=[], stack_wanted=[], years_experience=0, profile_text="")) == ""


@pytest.mark.parametrize("title,level", [
    ("Data Engineer Internship", "internship"), ("Intern Data Engineer", "internship"),
    ("Stage - Data Engineer", "internship"), ("Alternante data", "apprenticeship"),
    ("Apprentissage Python", "apprenticeship"), ("Working student data", "apprenticeship"),
    ("Werkstudent Data", "apprenticeship"), ("Praktikant Data", "internship"),
    ("Staff Data Engineer", "staff"), ("Lead Data Engineer", "lead"),
    ("Head of Data", "lead"), ("Junior Data Engineer", "junior"),
    ("Trainee Data Engineer", "junior"),
])
def test_explicit_level_exclusions_replace_title_keyword_lists(title, level):
    job = make_job(title=title, years_required=5)
    assert hard_filter(job, make_sp(excluded_levels=[level])) == f"niveau:{level}"
    assert hard_filter(job, make_sp(excluded_levels=[])) is None


def test_split_levels_are_excluded_separately():
    alternance = make_job(title="Alternance data engineer")
    assert hard_filter(alternance, make_sp(excluded_levels=["internship"])) is None
    assert hard_filter(make_job(title="Staff Data Engineer"),
                       make_sp(excluded_levels=["lead"])) is None


def test_an_offer_naming_two_levels_is_set_aside_only_if_both_are_excluded():
    both = make_job(title="Stage ou alternance - Data")
    assert hard_filter(both, make_sp(excluded_levels=["internship"])) is None
    assert hard_filter(both, make_sp(excluded_levels=["internship", "apprenticeship"])) == \
        "niveau:internship"


def test_an_unknown_level_is_not_excluded_and_target_levels_remain_soft():
    job = make_job(title="Data Engineer", years_required=None)
    assert hard_filter(job, make_sp(excluded_levels=["internship", "lead"])) is None
    assert hard_filter(make_job(title="Senior Data Engineer"), make_sp(levels=["junior"])) is None


@pytest.mark.parametrize("facts,allowed", [
    ({"work_mode": "remote"}, True),
    ({"description": "Fully remote position in France."}, True),
    ({"onsite_days_per_week": 0}, True),
    ({"work_mode": "hybrid", "remote": True}, False),
    ({"work_mode": "onsite", "onsite_days_per_week": 0}, False),
    ({"work_mode": "remote", "onsite_days_per_week": 2}, False),
    ({"remote": True}, False),  # source boolean can mean partial remote
    ({}, False),  # this opt-in rule needs confirmed full remote
])
def test_full_remote_is_required_only_in_the_selected_countries(facts, allowed):
    job = make_job(**facts)
    sp = make_sp(remote_countries=["FR"])
    assert hard_filter(job, sp) == (None if allowed else "remote:FR")
    job.country = "ES"
    assert hard_filter(job, sp) is None


def test_guided_profile_and_skill_levels_reach_the_refinement_prompt():
    sp = make_sp(stack_known_levels={"python": "advanced"},
                 stack_wanted_levels={"airflow": "expert"},
                 profile_details={"goals": "Build streaming systems", "experiences": [
                     {"role": "Data Engineer", "highlights": "Reduced pipeline failures"}]})
    text = refine_profile(sp)
    assert "python (advanced)" in text and "airflow (expert)" in text
    assert "Years of experience: 4" in text
    assert "Build streaming systems" in text and "Reduced pipeline failures" in text
    assert text.startswith("PROFIL DE TEST")
