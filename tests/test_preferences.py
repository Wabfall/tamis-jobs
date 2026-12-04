"""Declared preferences reach the score.

Measured on 2026-09-18 on the production database: 66 % of the top of the
basket in Ile-de-France while IdF makes only 51 % of the corpus, 5 jobs from
the greater west out of 1162, and 34 % of "Senior" titles at the top against 20
% by volume.
"""

from src.preferences import (grand_ouest_ceiling, mission_bonus_points,
                             paris_ladder_points, region_of, region_points,
                             role_points, title_points, years_points)
from tests.conftest import make_job


def test_nantes_and_rennes_are_the_grand_ouest():
    assert region_of(make_job(location="Nantes, Pays de la Loire, France")) == "grand_ouest"
    assert region_of(make_job(location="Rennes")) == "grand_ouest"


def test_paris_and_its_suburbs_are_idf():
    assert region_of(make_job(location="Paris")) == "idf"
    assert region_of(make_job(location="Boulogne-Billancourt, Île-de-France")) == "idf"
    # French LinkedIn ads carry this region code.
    assert region_of(make_job(location="Paris, A8, FR")) == "idf"


def test_other_french_cities_are_province():
    assert region_of(make_job(location="Lyon, Auvergne-Rhône-Alpes")) == "province"
    assert region_of(make_job(location="Lille")) == "province"


def test_a_remote_job_named_after_a_real_city_keeps_that_city():
    """A remote job announced in Bordeaux is lived in Bordeaux.

    Classifying it "remote" took away the provinces bonus it is entitled to: it
    happened to Betclic Bordeaux in the 2026-09-18 simulation.
    """
    job = make_job(location="Bordeaux, Nouvelle-Aquitaine, France", remote=True)
    assert region_of(job) == "province"


def test_remote_is_only_for_a_job_that_names_no_place():
    assert region_of(make_job(location="Remote", remote=True)) == "remote"
    assert region_of(make_job(location="", remote=True)) == "remote"


BONUS = {"grand_ouest": 10, "province": 5, "idf": 0, "remote": 0}
TITLE = {"senior": 8}


def test_the_grand_ouest_earns_more_than_the_rest_of_the_province():
    assert region_points(make_job(location="Nantes"), BONUS) == 10
    assert region_points(make_job(location="Lyon"), BONUS) == 5
    assert region_points(make_job(location="Paris"), BONUS) == 0


def test_no_region_bonus_configured_costs_nothing():
    assert region_points(make_job(location="Nantes"), None) == 0
    assert region_points(make_job(location="Nantes"), {}) == 0


def test_a_banal_senior_title_is_penalised():
    assert title_points(make_job(title="Senior Data Engineer"), TITLE) == 8
    assert title_points(make_job(title="Data Engineer Confirmé"), TITLE) == 8
    assert title_points(make_job(title="Sr. Analytics Engineer"), TITLE) == 8


def test_a_title_that_stands_out_pays_nothing():
    assert title_points(make_job(title="Data Engineer"), TITLE) == 0
    assert title_points(make_job(title="Analytics Engineer"), TITLE) == 0


def test_senior_must_be_a_word_not_a_fragment():
    """"Seniority" or "Sre" are not "Senior"."""
    assert title_points(make_job(title="Site Reliability Engineer"), TITLE) == 0


LADDER = {"S": 0, "A": 0, "B": 8, "C": 15}
TERMS = {"min_tjm": 400, "min_months": 8, "on_terms_bonus": 12}


def test_in_paris_an_unranked_employer_pays_the_most():
    job = make_job(location="Paris", tier="C")
    assert paris_ladder_points(job, LADDER, is_mission=False) == 15


def test_in_paris_a_prestigious_employer_pays_nothing():
    assert paris_ladder_points(make_job(location="Paris", tier="S"),
                               LADDER, is_mission=False) == 0
    assert paris_ladder_points(make_job(location="Paris", tier="A"),
                               LADDER, is_mission=False) == 0


def test_the_ladder_does_not_apply_outside_paris():
    job = make_job(location="Nantes", tier="C")
    assert paris_ladder_points(job, LADDER, is_mission=False) == 0


def test_the_ladder_spares_a_freelance_mission():
    """On a contract the tier is that of the publishing intermediary.

    The 208 contracts in the 2026-09-18 corpus are all rated C because
    Free-Work publishes under the broker's name, not the end client's. Applying
    the scale would punish the freelance track for data that does not exist.
    """
    job = make_job(location="Paris", tier="C")
    assert paris_ladder_points(job, LADDER, is_mission=True) == 0


def test_a_mission_on_terms_earns_the_bonus():
    job = make_job(tjm_min=450, tjm_max=500, duration_months=12)
    assert mission_bonus_points(job, TERMS, is_mission=True) == 12


def test_an_unstated_duration_does_not_block_the_bonus():
    """A third of ads do not publish a duration: requiring it would reward
    paperwork rather than conditions."""
    job = make_job(tjm_min=450, tjm_max=450, duration_months=None)
    assert mission_bonus_points(job, TERMS, is_mission=True) == 12


def test_a_short_mission_earns_nothing():
    job = make_job(tjm_min=450, tjm_max=450, duration_months=3)
    assert mission_bonus_points(job, TERMS, is_mission=True) == 0


def test_a_mission_below_the_daily_rate_earns_nothing():
    """The middle of the range decides: "350 to 420" does not hold 400."""
    job = make_job(tjm_min=350, tjm_max=420, duration_months=12)
    assert mission_bonus_points(job, TERMS, is_mission=True) == 0


def test_an_unpublished_daily_rate_blocks_the_bonus():
    """Without a rate, nothing proves the floor."""
    job = make_job(tjm_min=None, tjm_max=None, duration_months=12)
    assert mission_bonus_points(job, TERMS, is_mission=True) == 0


def test_a_salaried_job_never_earns_the_mission_bonus():
    job = make_job(tjm_min=450, duration_months=12)
    assert mission_bonus_points(job, TERMS, is_mission=False) == 0


def test_the_nantes_suburbs_count_as_the_grand_ouest():
    """Ads name the town, not the metropolis: Saint-Herblain and Reze are
    Nantes, and counted as "provinces" for not being named."""
    for city in ("Saint-Herblain", "Rezé", "Orvault, B5, FR", "Vertou",
                  "Couëron, B5, FR", "Ancenis, B5, FR"):
        assert region_of(make_job(location=city)) == "grand_ouest", city


def test_the_other_western_suburbs_count_too():
    for city in ("Beaucouzé, B5, FR", "Sotteville", "Cesson-Sévigné",
                  "Saint-Grégoire", "Hérouville-Saint-Clair"):
        assert region_of(make_job(location=city)) == "grand_ouest", city


def test_accented_departments_are_recognised():
    """The database writes "Finistere" with its accent; the regex did not have
    it."""
    for dep in ("Finistère", "Vendée", "Deux-Sèvres", "Côtes-d'Armor",
                "Indre-et-Loire", "Loiret", "Seine-Maritime", "Calvados"):
        assert region_of(make_job(location=dep)) == "grand_ouest", dep


def test_the_centre_val_de_loire_is_included():
    """Orleans was asked for by name, and Tours was already there."""
    for city in ("Orléans", "Orleans", "Blois", "Chartres", "Tours"):
        assert region_of(make_job(location=city)) == "grand_ouest", city


def test_new_orleans_is_not_the_loiret():
    """A bare "orleans" picks up Louisiana."""
    job = make_job(location="New Orleans, Louisiana, United States")
    assert region_of(job) != "grand_ouest"


def test_flers_en_escrebieux_is_not_normandy():
    """There is a Flers in Orne and another in Nord."""
    job = make_job(location="Flers-en-Escrebieux, Hauts-de-France, France")
    assert region_of(job) != "grand_ouest"


def test_the_rest_of_france_stays_province():
    for city in ("Lyon", "Bordeaux", "Toulouse", "Lille", "Marseille",
                  "Strasbourg", "Montpellier"):
        assert region_of(make_job(location=city)) == "province", city


def test_a_multi_city_posting_is_judged_on_its_first_city():
    """An ad published in twelve cities is not a job in the west because Nantes
    appears in tenth position.

    Measured on 2026-09-18: 1315 ads carry a multiple place, of which only one
    is kept — the effect is slim, but "Bordeaux, France; ...; Nantes, France;
    Paris, France" won the greater-west bonus.
    """
    spread = make_job(location="Bordeaux, France; Lyon, France; "
                                "Nantes, France; Paris, France")
    assert region_of(spread) == "province"

    nantes_one = make_job(location="Nantes; Paris, Paris, France")
    assert region_of(nantes_one) == "grand_ouest"


ROLE_SCALE = {"data_eng": 0, "autre": 0, "ops": 22, "analyse": 22,
               "science": 22, "gouvernance": 22, "produit": 22}


def test_an_off_target_family_costs_points():
    job = make_job()
    job.role_family = "ops"
    assert role_points(job, ROLE_SCALE) == 22


def test_the_candidates_own_family_costs_nothing():
    job = make_job()
    job.role_family = "data_eng"
    assert role_points(job, ROLE_SCALE) == 0


def test_an_unannotated_posting_costs_nothing():
    """The whole stock from before the backfill carries None. It must not dive."""
    job = make_job()
    job.role_family = None
    assert role_points(job, ROLE_SCALE) == 0


def test_ten_years_demanded_costs_the_most():
    """“Senior at three or four years OK, at ten years the gap is too big.”"""
    job = make_job()
    job.years_required = 10
    assert years_points(job, {"at_least_7": 6, "at_least_9": 15}) == 15


def test_seven_years_costs_the_lesser_step():
    job = make_job()
    job.years_required = 7
    assert years_points(job, {"at_least_7": 6, "at_least_9": 15}) == 6


def test_four_years_demanded_costs_nothing():
    """It is the right "Senior": the word must cost nothing here."""
    job = make_job()
    job.years_required = 4
    assert years_points(job, {"at_least_7": 6, "at_least_9": 15}) == 0


def test_unstated_years_cost_nothing():
    job = make_job()
    job.years_required = None
    assert years_points(job, {"at_least_7": 6, "at_least_9": 15}) == 0


def test_a_high_passion_waives_the_paris_ladder():
    """“For a Paris permanent job: either a big passion score, or...”"""
    job = make_job(location="Paris, France", tier="C")
    job.score_passion = 80
    assert paris_ladder_points(job, {"C": 15}, is_mission=False) == 0


def test_two_days_onsite_waives_the_paris_ladder():
    """“...or two days on site at most, three remote.”"""
    job = make_job(location="Paris, France", tier="C")
    job.score_passion = 0
    job.onsite_days_per_week = 2
    assert paris_ladder_points(job, {"C": 15}, is_mission=False) == 0


def test_a_silent_posting_does_not_waive_the_paris_ladder():
    """A silent ad is not a promise of remote work.

    833 of the 1,728 open jobs say nothing about the work mode: offering them
    the exception would empty the Paris scale of its meaning.
    """
    job = make_job(location="Paris, France", tier="C")
    job.score_passion = 0
    job.onsite_days_per_week = None
    assert paris_ladder_points(job, {"C": 15}, is_mission=False) == 15


def test_four_days_onsite_does_not_waive_the_paris_ladder():
    job = make_job(location="Paris, France", tier="C")
    job.score_passion = 0
    job.onsite_days_per_week = 4
    assert paris_ladder_points(job, {"C": 15}, is_mission=False) == 15


def test_the_grand_ouest_ceiling_needs_all_three_conditions():
    """Region, tier AND family. The family is not a refinement.

    Without it, the six jobs in the stock that triggered the rule on 2026-09-20
    were Data Scientist and DevSecOps — families rejected at 88-100 %.
    """
    job = make_job(location="Nantes, France", tier="A")
    job.role_family = "data_eng"
    assert grand_ouest_ceiling(job, 100) == 100

    job.role_family = "science"
    assert grand_ouest_ceiling(job, 100) is None

    job.role_family = "data_eng"
    job.tier = "C"
    assert grand_ouest_ceiling(job, 100) is None

    job = make_job(location="Paris, France", tier="A")
    job.role_family = "data_eng"
    assert grand_ouest_ceiling(job, 100) is None


def test_a_ceiling_of_zero_disables_the_rule():
    job = make_job(location="Nantes, France", tier="S")
    job.role_family = "data_eng"
    assert grand_ouest_ceiling(job, 0) is None


# --- batch 6 of open preferences: place from reference data, levels, liked
# companies -------------------------------------------------------------------

from src.preferences import level_of, level_points, levels_of, liked_points, place_region


def test_the_referential_gives_the_same_classes_as_the_regexes():
    for place, label in [("Nantes, Pays de la Loire, France", "grand_ouest"),
                         ("Paris, A8, FR", "idf"), ("Lyon", "province"),
                         ("Remote", "remote"), ("", "remote")]:
        job = make_job(location=place)
        assert place_region(job) == region_of(job) == label


def test_the_referential_fills_the_holes_of_the_regexes():
    """Saint-Cloud is in Ile-de-France, Royan in Charente-Maritime: the regexes
    left them in "provinces"."""
    assert region_of(make_job(location="Saint-Cloud")) == "province"
    assert place_region(make_job(location="Saint-Cloud")) == "idf"
    assert place_region(make_job(location="Royan")) == "grand_ouest"


def test_the_ladder_and_the_ceiling_take_the_class_they_are_given():
    job = make_job(location="Saint-Cloud", tier="C", role_family="data_eng")
    assert paris_ladder_points(job, {"C": 15}, is_mission=False) == 0
    assert paris_ladder_points(job, {"C": 15}, is_mission=False,
                               region="idf") == 15
    royan = make_job(location="Royan", tier="S", role_family="data_eng")
    assert grand_ouest_ceiling(royan, 100) is None
    assert grand_ouest_ceiling(royan, 100, region="grand_ouest") == 100


def test_the_title_says_the_level_first():
    assert level_of(make_job(title="Lead Data Engineer")) == "lead"
    assert level_of(make_job(title="Head of Data")) == "lead"
    assert level_of(make_job(title="Staff Engineer, Data")) == "staff"
    assert level_of(make_job(title="Principal Data Engineer")) == "staff"
    assert level_of(make_job(title="Architecte data")) == "staff"
    assert level_of(make_job(title="Senior Data Engineer")) == "senior"
    assert level_of(make_job(title="Ingénieur data confirmé")) == "confirme"
    assert level_of(make_job(title="Junior Data Engineer")) == "junior"
    # A fragment is not a word: "Leading" does not make a lead.
    assert level_of(make_job(title="Leading data platform")) is None


def test_the_required_years_say_the_level_when_the_title_is_silent():
    assert level_of(make_job(title="Data Engineer", years_required=1)) == "junior"
    assert level_of(make_job(title="Data Engineer", years_required=3)) == "confirme"
    assert level_of(make_job(title="Data Engineer", years_required=10)) == "senior"
    assert level_of(make_job(title="Data Engineer")) is None


def test_a_level_not_aimed_at_costs_the_penalty():
    senior = make_job(title="Senior Data Engineer")
    assert level_points(senior, ["junior", "confirme"], 12) == 12
    assert level_points(senior, ["senior"], 12) == 0


def test_no_level_chosen_or_no_level_known_costs_nothing():
    assert level_points(make_job(title="Senior Data Engineer"), [], 12) == 0
    assert level_points(make_job(title="Data Engineer"), ["junior"], 12) == 0


def test_a_liked_company_is_recognised_by_its_leading_words():
    liked_ones = {"decathlon": 5, "deezer": 8}
    assert liked_points(make_job(company="Decathlon France SAS"), liked_ones) == 5
    assert liked_points(make_job(company="Decathlon Digital"), liked_ones) == 5
    assert liked_points(make_job(company="Deezer"), liked_ones) == 8
    assert liked_points(make_job(company="Oxylane Decathlon"), liked_ones) == 0
    assert liked_points(make_job(company="Algolia"), liked_ones) == 0
    assert liked_points(make_job(company="Decathlon"), {}) == 0


def test_a_title_naming_both_levels_of_a_pair_has_both():
    assert levels_of(make_job(title="Stage ou alternance - Data")) == \
        ["internship", "apprenticeship"]
    assert levels_of(make_job(title="Staff / Lead Data Engineer")) == ["lead", "staff"]
    assert levels_of(make_job(title="Alternance data analyst")) == ["apprenticeship"]
    assert levels_of(make_job(title="Data Engineer")) == []


def test_a_level_penalty_spares_an_offer_if_one_of_its_levels_is_targeted():
    both = make_job(title="Stage ou alternance - Data")
    assert level_points(both, ["apprenticeship"], 10) == 0
    assert level_points(both, ["senior"], 10) == 10
    assert level_points(make_job(title="Staff Data Engineer"), ["lead"], 10) == 10
