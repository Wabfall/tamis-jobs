"""The taxonomy: `config/taxonomy.yaml` and what derives from it."""
import re
from pathlib import Path

from src import taxonomy
from src.preferences import role_points
from tests.conftest import make_job


def test_the_seven_original_families_are_kept():
    """The stock annotated before 2026-10-09 carries these codes."""
    for code in taxonomy.ORIGINAL_FAMILIES:
        assert code in taxonomy.ROLE_FAMILIES


def test_autre_comes_last_as_the_fallback():
    assert taxonomy.ROLE_FAMILIES[-1] == "autre"


def test_every_added_family_names_an_original_one():
    for code, legacy in taxonomy.LEGACY.items():
        assert legacy in taxonomy.ORIGINAL_FAMILIES, code


def test_the_taxonomy_is_wide_tech():
    """Software, data, DevOps, ML: the 2026-10-09 decision."""
    for code in ("backend", "frontend", "fullstack", "mobile", "ops",
                 "ml_eng", "ia_llm", "securite", "data_eng", "science"):
        assert code in taxonomy.ROLE_FAMILIES


def test_every_job_searches_and_matches_something():
    for job in taxonomy.JOBS.values():
        assert job.search, job.id
        assert job.match, job.id
        assert job.family in taxonomy.ROLE_FAMILIES


def test_an_added_family_inherits_the_penalty_of_its_origin():
    penalty = {"data_eng": 0, "autre": 0, "science": 22, "produit": 22,
               "ops": 22, "analyse": 22, "gouvernance": 22}
    expanded = taxonomy.expand_role_penalty(penalty)

    assert expanded["backend"] == penalty["autre"]
    assert expanded["ml_eng"] == penalty["science"]
    assert expanded["design"] == penalty["produit"]
    assert taxonomy.expand_role_penalty({}) == {}


def test_a_family_missing_from_a_scale_costs_what_its_origin_costs():
    """A scale written before the widening: a backend position costs what
    "autre" cost, the family it carried until then."""
    penalty = {"autre": 0, "science": 22}

    assert role_points(make_job(role_family="backend"), penalty) == 0
    assert role_points(make_job(role_family="ml_eng"), penalty) == 22


def test_config_terms_become_catalog_jobs_or_free_jobs():
    known, custom = taxonomy.jobs_for_terms(
        ["data engineer", "Ingénieur data", "databricks"])

    assert known == ["data_engineer"]
    assert custom == [{"label": "databricks", "keywords": ["databricks"],
                       "family": "autre"}]


def test_the_opened_countries_are_collected():
    """Tier S of docs/sources-europe.md: LinkedIn, Indeed and WTTJ cover them."""
    assert {code for code, c in taxonomy.COUNTRIES.items() if c["collect"]} == \
        {"FR", "ES", "IT", "GB", "DE", "NL", "BE", "PT"}


def test_the_taxonomy_ships_in_the_image():
    """It is read at startup: missing from the image, the bot does not start."""
    ignored = Path(".dockerignore").read_text(encoding="utf-8").splitlines()
    assert not any(re.fullmatch(r"config/?(\*.*|taxonomy\.yaml)?", line.strip())
                   for line in ignored)


def test_french_word_orders_of_data_and_ai_titles_are_recognised():
    """Measured on 2026-10-09 on the VPS stock: these titles were kept by the
    old filter and refused by the roles gate."""
    from src.search_plan import title_wanted
    from tests.scoring_fixtures import make_sp
    sp = make_sp(jobs=["data_engineer", "ai_engineer"], custom_jobs=[])

    for title in ("Data Ingénieur(e)", "Ingénieur de données/Ingénieure de données",
                  "Data & IA Engineer - Freelance (H/F)", "Data / IA Engineer",
                  "AI Software Engineer - TypeScript & LLM"):
        assert title_wanted(title, sp), title
    assert not title_wanted("Data Analyst", sp)
