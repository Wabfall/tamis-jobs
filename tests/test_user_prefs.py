"""The expectations form and its translation into the scorer's scales."""
import copy
import dataclasses
import itertools
import json
from dataclasses import fields

import pytest

from src.config import load_config
from src.main import load_profile
from src.scorer import rescore
from src.user_prefs import (PreferencesError, UserPreferences, alert_ceiling,
                            digest_floor, from_config, importance_of, to_dict,
                            to_scoring, validate, weight_of)
from src.user_prefs import PROMPT_STACK, ScoringPrefs, prompt_passion
from tests.conftest import make_job
from tests.conftest import EXAMPLE_CONFIG

# The text `main()` passes to the prefill: the profile flattened by
# `load_profile`, not the raw file.
PROFILE = load_profile("config/profile.example.yaml")


@pytest.fixture
def cfg(monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    return load_config(EXAMPLE_CONFIG)


# One offer per scorer rule: western France ceiling, Paris ladder and years
# required, mission within its floors, days on site outside data.
JOBS = [
    dict(location="Nantes, France", tier="A", role_family="data_eng"),
    dict(location="Paris, France", tier="B", role_family="analyse",
         title="Senior Data Analyst", years_required=10),
    dict(location="Rennes, France", contract="contractor", tjm_min=450,
         tjm_max=500, duration_months=10, role_family="data_eng"),
    dict(location="Lyon, France", onsite_days_per_week=4, role_family="ops"),
]
# The places of `tests/test_preferences.py`, those that pin `region_of`:
# account no. 1's zones must give them the same points (schema 3).
LOCATIONS = [
    "Nantes, Pays de la Loire, France", "Rennes", "Angers", "Paris",
    "Boulogne-Billancourt, Île-de-France", "Paris, A8, FR",
    "Lyon, Auvergne-Rhône-Alpes", "Lille", "Bordeaux, Nouvelle-Aquitaine, France",
    "Remote", "", "France", "Saint-Herblain", "Rezé", "Orvault, B5, FR",
    "Couëron, B5, FR", "Ancenis, B5, FR", "Beaucouzé, B5, FR", "Sotteville",
    "Cesson-Sévigné", "Saint-Grégoire", "Hérouville-Saint-Clair", "Finistère",
    "Vendée", "Deux-Sèvres", "Côtes-d'Armor", "Indre-et-Loire", "Loiret",
    "Seine-Maritime", "Calvados", "Orléans", "Blois", "Chartres", "Tours",
    "Niort", "La Rochelle", "Flers-en-Escrebieux, Hauts-de-France, France",
    "Toulouse", "Marseille", "Strasbourg", "Montpellier",
    "Bordeaux, France; Lyon, France; Nantes, France; Paris, France",
    "Nantes; Paris, Paris, France", "Sophia Antipolis", "Issy-les-Moulineaux",
    "Paris La Défense", "Saint-Denis", "Angers, Pays de la Loire, France",
]


def _job(**kwargs):
    return make_job(score_growth=80, score_stack=75, score_passion=20, **kwargs)


def _rescore(job, finance, source):
    """`source` is `cfg.search` or a `ScoringPrefs`: same attribute names."""
    return rescore(copy.deepcopy(job), finance, source.weights,
                   source.seniority_penalty, source.tier_bonus,
                   source.mission_terms, source.work_mode_penalty,
                   source.preferences)


def test_scoring_prefs_carry_every_scale_of_the_config(cfg):
    sp = ScoringPrefs.from_config(cfg)
    s = cfg.search

    assert sp.weights == s.weights
    assert sp.seniority_penalty == s.seniority_penalty
    assert sp.mission_terms == s.mission_terms
    assert sp.work_mode_penalty == s.work_mode_penalty
    assert sp.tier_bonus == s.tier_bonus
    # Region and cities are zones there (schema 3); the level penalty, which
    # the config ignores, takes the form's default (no level is targeted: it
    # does not play); the rest identical.
    assert sp.preferences.levels == []
    assert dataclasses.replace(sp.preferences, zones=None, region_bonus=s.preferences.region_bonus,
                               city_bonus=s.preferences.city_bonus,
                               level_penalty=0) == s.preferences
    assert (sp.alert_threshold, sp.digest_threshold, sp.digest_size) == \
        (s.alert_threshold, s.digest_threshold, s.digest_size)


def test_the_config_path_has_no_hard_filter(cfg):
    """Today no hard filter is specific to the user: consultancies for
    permanent jobs and languages are set aside upstream, for everyone, by
    `filters.py`. The default values say so."""
    sp = ScoringPrefs.from_config(cfg)

    assert sp.excluded_role_families == []
    assert sp.contracts == ["permanent", "contractor"]
    assert (sp.esn_ok_cdi, sp.esn_ok_freelance) == (False, True)
    assert all(not z["excluded"] for z in sp.preferences.zones)
    assert (sp.zones_only, sp.remote) == (False, "accepted")
    assert sp.languages == ["fr", "en"]
    assert sp.profile_text == ""




def test_without_a_profile_the_prompt_still_speaks(cfg):
    sp = ScoringPrefs.from_config(cfg)

    assert sp.stack_known == []
    assert sp.years_experience == 0          # 0 = inconnu
    assert sp.stack_wanted == list(PROMPT_STACK)
    assert sp.passion_sectors == prompt_passion(cfg)




@pytest.mark.parametrize("fields", JOBS + [dict(location=loc) for loc in LOCATIONS])
def test_the_scorer_scores_the_same_through_scoring_prefs(cfg, fields):
    """The batch's invariant: through its zones, account no. 1 keeps its
    points."""
    job = _job(**fields)

    assert _rescore(job, cfg.finance, ScoringPrefs.from_config(cfg)) == \
        _rescore(job, cfg.finance, cfg.search)


def _refusal(data) -> PreferencesError:
    with pytest.raises(PreferencesError) as exc:
        validate(data)
    return exc.value


def test_an_empty_form_gives_the_defaults():
    assert validate({}) == UserPreferences()


def test_every_field_has_a_check():
    """A field added to the dataclass without a validation rule would pass as
    is from the browser to the database."""
    from src.user_prefs import _CHECKS

    assert set(_CHECKS) == {f.name for f in fields(UserPreferences)}


def test_the_dict_goes_through_json_and_back():
    p = validate({"onsite_days_penalty": {"3": 5},
                  "zones": [{"place": "fr:city:angers", "bonus": 4}],
                  "wanted_families": ["data_eng"]})

    raw = json.loads(json.dumps(to_dict(p)))

    assert raw["onsite_days_penalty"] == {"3": 5}   # JSON only has text keys
    assert validate(raw) == p


def test_an_unknown_field_is_named():
    error = _refusal({"alert_treshold": 70})
    assert error.field == "alert_treshold"


def test_a_non_object_is_refused_without_a_field():
    error = _refusal(["pas", "un", "objet"])
    assert error.field is None


def test_a_boolean_is_not_a_number():
    """In Python True == 1: without this refusal, a box ticked by mistake would
    become a one-offer digest."""
    assert _refusal({"digest_size": True}).field == "digest_size"


def test_a_threshold_outside_0_100_is_refused():
    error = _refusal({"alert_threshold": 101})
    assert error.field == "alert_threshold"
    assert "100" in error.message


def test_an_unknown_place_is_refused():
    assert _refusal({"zones": [{"place": "fr:city:atlantide"}]}).field == "zones.0"


def test_a_negative_bonus_names_its_key():
    error = _refusal({"zones": [{"place": "fr:region:bretagne", "bonus": -1}]})
    assert error.field == "zones.0.bonus"


def test_a_radius_only_goes_around_a_city():
    assert _refusal({"zones": [{"place": "fr:region:bretagne",
                              "radius_km": 50}]}).field == "zones.0"
    assert _refusal({"zones": [{"place": "fr:city:nantes",
                              "radius_km": 201}]}).field == "zones.0.radius_km"


def test_a_zone_comes_back_complete():
    assert validate({"zones": [{"place": "fr:city:nantes"}]}).zones == \
        [{"place": "fr:city:nantes", "radius_km": 0, "bonus": 0,
          "excluded": False}]


def test_a_zone_twice_is_refused():
    zone = {"place": "fr:city:nantes", "radius_km": 30}
    assert _refusal({"zones": [zone, dict(zone)]}).field == "zones.1"


def test_the_remote_mode_is_a_closed_choice():
    assert _refusal({"remote": "maybe"}).field == "remote"


def test_closed_lists_come_back_in_canonical_order():
    """The browser's order must not decide whether two `ScoringPrefs` are
    equal: `["freelance", "cdi"]` and `["cdi", "freelance"]` say the same
    thing."""
    assert validate({"contracts": ["freelance", "cdi", "cdi"]}).contracts == \
        ["cdi", "freelance"]


def test_an_unknown_family_is_refused():
    assert _refusal({"wanted_families": ["data_engineering"]}).field == \
        "wanted_families"


def test_partial_mission_terms_keep_the_other_defaults():
    """The same rule as `load_config`, which merges the declared floors with
    the code's."""
    terms = validate({"mission_terms": {"min_tjm": 500}}).mission_terms
    assert terms["min_tjm"] == 500
    assert terms["min_months"] == 8


def test_a_tjm_floor_is_not_capped_at_100():
    assert validate({"mission_terms": {"min_tjm": 650}}).mission_terms["min_tjm"] == 650


def test_onsite_days_run_from_0_to_5():
    assert validate({"onsite_days_penalty": {"4": 6}}).onsite_days_penalty == {4: 6}
    assert _refusal({"onsite_days_penalty": {"6": 1}}).field == "onsite_days_penalty"


def test_free_words_are_trimmed_folded_and_deduplicated():
    p = validate({"stack_known": [" Python", "python", "dbt", ""]})
    assert p.stack_known == ["python", "dbt"]


def test_a_language_is_an_iso_code():
    assert _refusal({"languages": ["french"]}).field == "languages"


def test_years_of_experience_is_a_number_zero_meaning_unknown():
    """`ScoringPrefs.years_experience` is an integer (amendment, point 9):
    unknown is written 0, not null."""
    assert validate({}).years_experience == 0
    assert validate({"years_experience": 4}).years_experience == 4
    assert _refusal({"years_experience": None}).field == "years_experience"


def test_passion_sectors_carry_an_importance_from_0_to_5():
    p = validate({"passion_sectors": {" Musique ": 5, "jeu vidéo": 2}})
    # Folded onto the taxonomy's vocabulary, the one annotation produces: "jeu
    # vidéo" is the sector "jeu_video".
    assert p.passion_sectors == {"musique": 5, "jeu_video": 2}
    assert _refusal({"passion_sectors": {"musique": 6}}).field == \
        "passion_sectors.musique"


def test_a_passion_outside_the_sector_vocabulary_is_refused():
    """A passion the model never produces would bring nothing closer."""
    assert _refusal({"passion_sectors": {"concerts": 4}}).field == "passion_sectors"


def test_the_refine_threshold_defaults_to_the_digest_threshold():
    assert validate({}).refine_threshold == 55
    assert _refusal({"refine_threshold": 101}).field == "refine_threshold"


OWNER_WEIGHTS = {"growth": 32, "stack": 34, "passion": 18, "money": 12, "housing": 4}


def test_the_ceilings_of_the_owner_weights():
    """The config.yml figures: 74 is "the exact ceiling of an excellent data
    job with no passion link and no bonus"."""
    assert alert_ceiling(OWNER_WEIGHTS) == 74
    assert digest_floor(OWNER_WEIGHTS) == 59


def test_an_unreachable_alert_threshold_is_refused_and_says_why():
    error = _refusal({"alert_threshold": 75})

    assert error.field == "alert_threshold"
    assert "74" in error.message          # the ceiling, to know where to come down to
    assert "passion" in error.message     # and what lowers it


def test_the_reachable_ceiling_itself_is_accepted():
    assert validate({"alert_threshold": 74}).alert_threshold == 74


def test_the_importance_sliders_alone_would_break_the_owner_alert():
    """Why raw weights are the saved field: rounding to the 0-5 scale (x7)
    gives 35/35/21/14/7, and the ceiling falls to 73."""
    rounded = {"growth": 35, "stack": 35, "passion": 21, "money": 14, "housing": 7}

    error = _refusal({"weights": rounded, "alert_threshold": 74})

    assert error.field == "alert_threshold"
    assert "73" in error.message


def test_a_digest_threshold_an_ordinary_good_job_cannot_reach_is_refused():
    error = _refusal({"digest_threshold": 60})

    assert error.field == "digest_threshold"
    assert "59" in error.message


def test_weights_cannot_leave_an_unsalaried_job_without_any_axis():
    """Without salary or move, `weighted_score` only keeps growth, stack and
    passion. All three at zero: division by zero at the first score."""
    error = _refusal({"weights": {"growth": 0, "stack": 0, "passion": 0,
                                 "money": 50, "housing": 50}})
    assert error.field == "weights"


def test_a_family_cannot_be_wanted_and_excluded():
    error = _refusal({"wanted_families": ["data_eng"],
                     "excluded_families": ["data_eng"]})
    assert error.field == "excluded_families"


def test_excluding_every_family_is_refused():
    from src.llm import ROLE_FAMILIES

    assert _refusal({"excluded_families": list(ROLE_FAMILIES)}).field == \
        "excluded_families"


def test_at_least_one_contract():
    assert _refusal({"contracts": []}).field == "contracts"


def test_excluding_every_zone_is_refused():
    assert _refusal({"zones": [{"place": "fr:country:fr", "excluded": True}],
                   "remote": "refused"}).field == "zones"


def test_only_these_zones_needs_a_wanted_zone():
    assert _refusal({"zones_only": True}).field == "zones_only"
    assert _refusal({"zones_only": True, "zones": [
        {"place": "fr:region:bretagne", "excluded": True}]}).field == "zones_only"


def test_at_least_one_working_language():
    assert _refusal({"languages": []}).field == "languages"


def test_the_reference_city_must_be_one_the_costs_are_known_for(cfg):
    """Amendment no. 2: without reference costs, the disposable income means
    nothing. The message names the wrong city and points to the list, rather
    than dumping the 45 raw keys (audit bug 9)."""
    city_names = cfg.finance.cities

    with pytest.raises(PreferencesError) as exc:
        validate({"baseline_city": "narnia"}, cities=city_names)

    assert exc.value.field == "baseline_city"
    assert "narnia" in exc.value.message
    assert "barcelona" not in exc.value.message


def test_an_empty_reference_city_is_accepted(cfg):
    """Audit bug 9: a city outside the cost table (Angers, Brest, Rouen…) must
    not block saving. Empty = the money axis stays unknown."""
    assert validate({}, cities=None).baseline_city == ""
    assert validate({}, cities=cfg.finance.cities).baseline_city == ""


def test_the_remote_city_may_stay_unknown_but_not_invented(cfg):
    city_names = cfg.finance.cities
    base = {"baseline_city": "barcelona"}

    assert validate(dict(base, remote_residence_city=None),
                    cities=city_names).remote_residence_city is None
    assert validate(dict(base, remote_residence_city="Madrid"),
                    cities=city_names).remote_residence_city == "madrid"
    with pytest.raises(PreferencesError) as exc:
        validate(dict(base, remote_residence_city="narnia"), cities=city_names)
    assert exc.value.field == "remote_residence_city"


def test_a_monthly_net_is_not_an_annual_salary():
    assert validate({"current_net_monthly": 2700}).current_net_monthly == 2700
    assert _refusal({"current_net_monthly": 120000}).field == "current_net_monthly"


def test_no_wanted_family_means_no_family_penalty():
    """The case of an invitee who has not said anything yet: no family
    penalised."""
    assert to_scoring(validate({})).preferences.role_penalty == {}


def test_wanted_families_cost_nothing_and_the_others_cost_the_penalty():
    sp = to_scoring(validate({"wanted_families": ["data_eng", "autre"],
                              "off_family_penalty": 22}))

    from src.llm import ROLE_FAMILIES
    # All the taxonomy's families, including those added since the original
    # seven: a family the person did not want costs the penalty, whichever it
    # is.
    assert sp.preferences.role_penalty == {
        family_code: 0 if family_code in ("data_eng", "autre") else 22
        for family_code in ROLE_FAMILIES
    }


def test_an_excluded_family_becomes_a_hard_filter():
    sp = to_scoring(validate({"wanted_families": ["data_eng"],
                              "excluded_families": ["ops"]}))

    assert sp.excluded_role_families == ["ops"]
    # The scale knows it too: if the filter ever fails, it stays penalised.
    assert sp.preferences.role_penalty["ops"] == 22


def test_contracts_are_translated_to_the_job_vocabulary():
    assert to_scoring(validate({"contracts": ["freelance"]})).contracts == ["contractor"]


def test_the_scales_reach_the_preference_config():
    sp = to_scoring(validate({
        "zones": [{"place": "fr:city:rennes", "bonus": 22}],
        "remote": "preferred", "remote_bonus": 3,
        "title_penalty": {"senior": 8}, "paris_tier_ladder": {"C": 15},
        "years_required_penalty": {"at_least_9": 15},
        "onsite_days_penalty": {"5": 10}, "grand_ouest_ceiling": 100,
    }))

    assert sp.preferences.zones == [{"place": "fr:city:rennes", "radius_km": 0,
                                     "bonus": 22, "excluded": False}]
    assert sp.preferences.remote_bonus == 3
    assert sp.preferences.region_bonus == {} and sp.preferences.city_bonus == {}
    assert sp.preferences.title_penalty == {"senior": 8}
    assert sp.preferences.paris_tier_ladder == {"C": 15}
    assert sp.preferences.years_required_penalty == {"at_least_9": 15}
    assert sp.preferences.onsite_days_penalty == {5: 10}
    assert sp.preferences.grand_ouest_ceiling == 100


def test_the_scoring_prefs_do_not_share_state_with_the_form():
    p = validate({"zones": [{"place": "fr:region:ile-de-france", "bonus": 3}]})
    sp = to_scoring(p)
    sp.preferences.zones[0]["bonus"] = 50
    sp.weights["growth"] = 1

    assert p.zones[0]["bonus"] == 3
    assert p.weights["growth"] == 32


def test_the_candidate_facts_reach_the_scoring_prefs():
    """Amendment, point 9: what batch 4's stage 2 reads to approximate growth,
    stack and passion without a model call."""
    sp = to_scoring(validate({
        "stack_known": ["python"], "stack_wanted": ["spark"],
        "passion_sectors": {"musique": 4}, "years_experience": 6,
        "min_salary_cdi": 55000, "refine_threshold": 60,
        "current_net_monthly": 2400, "baseline_city": "nantes",
        "remote_residence_city": "angers",
    }))

    assert sp.stack_known == ["python"]
    assert sp.stack_wanted == ["spark"]
    assert sp.passion_sectors == {"musique": 4}
    assert sp.years_experience == 6
    assert sp.min_salary_cdi == 55000
    assert sp.refine_threshold == 60
    assert sp.current_net_monthly == 2400
    assert sp.baseline_city == "nantes"
    assert sp.remote_residence_city == "angers"


def test_the_prefilled_owner_gives_back_exactly_the_config(cfg):
    """The batch's invariant: prefilled account no. 1 gives the same scales as
    the current configuration. Equality of the whole object, filters and
    profile included."""
    assert to_scoring(from_config(cfg, PROFILE)) == \
        ScoringPrefs.from_config(cfg, profile_text=PROFILE)


@pytest.mark.parametrize("fields", JOBS)
def test_the_prefilled_owner_scores_like_the_config(cfg, fields):
    """The same thing, seen from the score: what user no. 1 will see when the
    flag switches."""
    job = _job(**fields)
    sp = to_scoring(from_config(cfg, PROFILE))

    assert _rescore(job, cfg.finance, sp) == _rescore(job, cfg.finance, cfg.search)




def test_a_free_text_profile_prefills_what_it_can_and_breaks_nothing(cfg):
    """A free-text profile states neither stack nor years; the prompt always
    speaks."""
    p = from_config(cfg, "Data analyst, cinq ans, Lyon.")

    assert p.years_experience == 0
    assert p.stack_known == []
    assert p.passion_sectors == prompt_passion(cfg)


def test_an_empty_role_penalty_means_no_family_preference(cfg):
    cfg.search.preferences.role_penalty = {}

    p = from_config(cfg, "")

    assert p.wanted_families == []
    assert to_scoring(p).preferences.role_penalty == {}


def test_a_non_uniform_role_penalty_is_refused_rather_than_flattened(cfg):
    """The form can only express one penalty for all the families not wanted.
    Flattening silently would change account no. 1's score."""
    cfg.search.preferences.role_penalty["ops"] = 10

    with pytest.raises(ValueError, match="role_penalty"):
        from_config(cfg, "")


def test_a_role_penalty_that_skips_a_family_is_refused(cfg):
    del cfg.search.preferences.role_penalty["ops"]

    with pytest.raises(ValueError, match="role_penalty"):
        from_config(cfg, "")


def test_the_importance_scale_shows_the_owner_weights_without_moving_them():
    assert {axis: importance_of(weight) for axis, weight in OWNER_WEIGHTS.items()} == \
        {"growth": 5, "stack": 5, "passion": 3, "money": 2, "housing": 1}
    assert [weight_of(i) for i in range(6)] == [0, 7, 14, 21, 28, 35]
    assert importance_of(100) == 5


def test_no_zero_to_five_scale_gives_back_the_owner_weights():
    """Why raw weights are the saved field.

    `weighted_score` divides by the sum of the weights: two proportional sets
    rate the same. A 0-5 scale would therefore be enough if a quintuple of
    integers from 0 to 5 were proportional to 32/34/18/12/4, i.e. 16:17:9:6:2.
    There is none.
    """
    target = (32, 34, 18, 12, 4)
    for ladder in itertools.product(range(6), repeat=5):
        if not any(ladder):
            continue
        proportional = all(e * target[0] == c * ladder[0]
                            for e, c in zip(ladder, target))
        assert not proportional, ladder


# --- schema v2 (2026-10-09) --------------------------------------------------

from src import taxonomy
from src.user_prefs import SCHEMA_VERSION, migrate


def test_jobs_come_from_the_catalog():
    assert validate({"jobs": ["backend_developer", "data_engineer"]}).jobs == \
        ["data_engineer", "backend_developer"]          # catalogue order
    assert _refusal({"jobs": ["astronaute"]}).field == "jobs"


def test_a_job_in_an_excluded_family_is_a_contradiction():
    assert _refusal({"jobs": ["data_analyst"],
                   "excluded_families": ["analyse"]}).field == "jobs"


def test_a_free_job_needs_a_label_keywords_and_a_known_family():
    p = validate({"custom_jobs": [{"label": " Data Platform ",
                                   "keywords": ["Data Platform", "DataOps"],
                                   "family": "data_eng"}]})
    assert p.custom_jobs == [{"label": "Data Platform",
                              "keywords": ["data platform", "dataops"],
                              "family": "data_eng"}]
    assert _refusal({"custom_jobs": [{"label": "X", "keywords": []}]}).field == \
        "custom_jobs.0"
    assert _refusal({"custom_jobs": [{"label": "X", "keywords": ["x"],
                                    "family": "astronomie"}]}).field == \
        "custom_jobs.0"


def test_the_european_countries_are_selectable_and_one_is_required():
    assert validate({"countries": ["IT", "FR", "ES"]}).countries == \
        ["FR", "ES", "IT"]
    assert validate({"countries": ["DE", "GB", "PT"]}).countries == \
        ["GB", "DE", "PT"]
    assert validate({}).countries == ["FR"]
    assert _refusal({"countries": []}).field == "countries"
    assert _refusal({"countries": ["CH"]}).field == "countries"


def test_levels_companies_and_excluded_words_are_validated():
    p = validate({"levels": ["senior", "confirme"],
                  "companies_liked": {"Deezer": 10},
                  "companies_blocked": ["ACME"],
                  "title_exclude": ["Stage"]})
    assert p.levels == ["confirme", "senior"]
    assert p.companies_liked == {"deezer": 10}
    assert p.companies_blocked == ["acme"]
    assert p.title_exclude == ["stage"]
    assert _refusal({"levels": ["stagiaire"]}).field == "levels"
    assert _refusal({"companies_liked": {"deezer": 21}}).field == \
        "companies_liked.deezer"


def test_only_the_current_schema_is_saved():
    assert validate({}).schema_version == SCHEMA_VERSION
    assert _refusal({"schema_version": 1}).field == "schema_version"


V1 = {"wanted_families": ["data_eng", "autre"], "excluded_families": ["produit"],
      "passion_sectors": {"musique": 5, "jeu vidéo": 3, "concerts": 4},
      "digest_size": 7}


def test_a_v1_document_inherits_the_new_families_from_their_origin():
    doc = migrate(V1)

    assert "backend" in doc["wanted_families"]        # breaks away from "autre"
    assert "ml_eng" not in doc["wanted_families"]     # from "science"
    assert "design" in doc["excluded_families"]       # from "produit"
    assert doc["schema_version"] == SCHEMA_VERSION


def test_a_v1_document_searches_only_the_families_it_named():
    """Wanting "autre" does not make it search for all of software development."""
    doc = migrate(V1)

    assert doc["jobs"] == [j.id for j in taxonomy.JOBS.values()
                           if j.family == "data_eng"]


def test_a_v1_document_keeps_known_passions_and_drops_the_others():
    assert migrate(V1)["passion_sectors"] == {"musique": 5, "jeu_video": 3}


def test_the_migration_is_idempotent_and_validates():
    once = migrate(V1)

    assert migrate(once) == once
    assert validate(once).digest_size == 7


def test_a_migrated_v1_document_scores_like_before():
    """The family penalty of a v1 document, once migrated, is the one the
    widened config gives: a backend offer still costs nothing."""
    from src.preferences import role_points
    sp = to_scoring(validate(migrate(V1)))
    penalty = sp.preferences.role_penalty

    assert role_points(make_job(role_family="backend"), penalty) == 0
    assert role_points(make_job(role_family="ml_eng"), penalty) == 22


def test_the_owner_keeps_his_search_terms_as_jobs(cfg):
    p = from_config(cfg, PROFILE)
    custom = [j["label"] for j in p.custom_jobs]

    for job_id in ("data_engineer", "analytics_engineer", "ml_engineer",
                   "mlops_engineer", "ai_engineer", "data_scientist"):
        assert job_id in p.jobs
    assert "databricks" in custom and "snowflake" in custom
    assert p.countries == ["FR"]
    assert "stage" in p.title_exclude


def test_every_owner_search_term_survives_as_a_job(cfg):
    """No term of config.yml gets lost on the way to the jobs."""
    from src.user_prefs import OWNER_SEARCH_TERMS
    p = from_config(cfg, PROFILE)
    searched = {taxonomy.fold(t) for j in p.jobs for t in taxonomy.JOBS[j].search}
    searched |= {k for j in p.custom_jobs for k in j["keywords"]}

    for term in OWNER_SEARCH_TERMS:
        assert taxonomy.fold(term) in searched, term


def test_guided_preferences_round_trip_and_scoring_copies():
    raw = dict(
        stack_known=["Python", "dbt"], stack_known_levels={"Python": "advanced"},
        stack_wanted=["Apache Flink"], stack_wanted_levels={"Apache Flink": "working"},
        levels=["junior", "confirme"], excluded_levels=["internship", "lead"],
        countries=["FR", "ES"], remote_countries=["ES"],
        profile_details={"headline": " Data Engineer ", "goals": "Streaming",
                         "experiences": [{"role": "Engineer", "company": "Studio",
                                          "start": "2022-01", "end": "2024-06",
                                          "highlights": "Built a reliable pipeline"}]},
        profile_text="Original imported YAML\n",
    )
    prefs = validate(raw)
    assert validate(to_dict(prefs)) == prefs
    assert prefs.stack_known_levels == {"python": "advanced"}
    assert prefs.profile_details["headline"] == "Data Engineer"
    scoring = to_scoring(prefs)
    assert scoring.excluded_levels == ["internship", "lead"]
    assert scoring.remote_countries == ["ES"]
    scoring.profile_details["experiences"][0]["role"] = "Changed"
    scoring.stack_known_levels["python"] = "beginner"
    assert prefs.profile_details["experiences"][0]["role"] == "Engineer"
    assert prefs.stack_known_levels["python"] == "advanced"
    assert prefs.profile_text == raw["profile_text"]


@pytest.mark.parametrize("patch,field", [
    ({"levels": ["lead"], "excluded_levels": ["lead"]}, "excluded_levels"),
    ({"remote_countries": ["ES"]}, "remote_countries"),
    ({"stack_known_levels": {"python": "expert"}}, "stack_known_levels"),
    ({"stack_known": ["python"], "stack_known_levels": {"python": "god"}}, "stack_known_levels.python"),
    ({"stack_known_levels": {"": "expert"}}, "stack_known_levels"),
    ({"profile_details": {"unknown": "value"}}, "profile_details"),
    ({"profile_details": {"experiences": "not a list"}}, "profile_details.experiences"),
    ({"profile_details": {"experiences": [{}] * 21}}, "profile_details.experiences"),
    ({"profile_details": {"experiences": [{"start": "2024-13"}]}}, "profile_details.experiences.0.start"),
    ({"profile_details": {"experiences": [{"start": "2024-01", "end": "2023-01"}]}}, "profile_details.experiences.0.end"),
    ({"profile_details": {"goals": "x" * 20001}}, "profile_details.goals"),
])
def test_guided_preferences_reject_invalid_or_contradictory_values(patch, field):
    with pytest.raises(PreferencesError) as error:
        validate(patch)
    assert error.value.field == field


def test_liked_companies_allow_a_hundred_entries_other_pairs_stay_at_thirty():
    import pytest
    from src import user_prefs
    liked = {f"company {i}": 10 for i in range(100)}
    assert len(user_prefs._pairs("companies_liked", liked, high=20,
                                 max_pairs=user_prefs._MAX_LIKED)) == 100
    with pytest.raises(user_prefs.PreferencesError):
        user_prefs._pairs("companies_liked", {**liked, "one more": 1}, high=20,
                          max_pairs=user_prefs._MAX_LIKED)
    with pytest.raises(user_prefs.PreferencesError):
        user_prefs._pairs("passion_sectors", {f"s{i}": 1 for i in range(31)}, high=5)


# --- schema v4 (2026-12-04): split levels -------------------------------------

def test_a_v3_document_keeps_the_meaning_of_its_merged_levels():
    doc = migrate({"schema_version": 3, "levels": ["confirme", "lead"],
                   "excluded_levels": ["internship", "junior"]})
    assert doc["schema_version"] == SCHEMA_VERSION == 4
    assert doc["levels"] == ["confirme", "lead", "staff"]
    assert doc["excluded_levels"] == ["internship", "apprenticeship", "junior"]
    p = validate(doc)
    assert p.levels == ["confirme", "lead", "staff"]
    assert p.excluded_levels == ["internship", "apprenticeship", "junior"]


def test_a_v3_document_without_levels_is_left_alone():
    doc = migrate({"schema_version": 3})
    assert "levels" not in doc and doc["schema_version"] == 4


def test_the_split_levels_can_be_chosen_apart():
    p = validate({"levels": ["apprenticeship", "staff"],
                  "excluded_levels": ["internship", "lead"]})
    assert p.levels == ["apprenticeship", "staff"]
    assert p.excluded_levels == ["internship", "lead"]
