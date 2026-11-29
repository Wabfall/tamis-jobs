"""What stage 2 reads in ScoringPrefs (contract amendment, point 9)."""
import dataclasses

from src import user_prefs
from src.user_prefs import ScoringPrefs
from tests.scoring_fixtures import make_config

PROFILE = """
situation:
  annees_experience: 4
competences:
  data_engineering: [Python, dbt, SQL, BigQuery]
centres_interet: [musique, football]
"""

LOT4_FIELDS = {"stack_known", "stack_wanted", "passion_sectors",
               "years_experience", "min_salary_cdi", "refine_threshold",
               # Amendment no. 2, point 14: the declared financial situation.
               "current_net_monthly", "baseline_city", "remote_residence_city"}


def test_scoring_prefs_carry_what_stage_two_reads():
    """If this test fails, the shipped batch 3 does not apply the amendment:
    fix it there, not here."""
    field_names = {f.name for f in dataclasses.fields(ScoringPrefs)}

    assert LOT4_FIELDS <= field_names, LOT4_FIELDS - field_names


def test_the_owner_keeps_what_the_old_prompt_knew():
    """Account #1 finds what SCORING_SYSTEM hard-coded."""
    sp = user_prefs.to_scoring(user_prefs.from_config(make_config(), PROFILE))

    assert "python" in [s.lower() for s in sp.stack_known]
    assert set(sp.passion_sectors) >= {"musique", "football"}
    assert all(0 <= v <= 5 for v in sp.passion_sectors.values())
    assert sp.years_experience == 4
    assert 0 <= sp.refine_threshold <= 100
    # Prefilled from config.yml: account #1's finances do not move.
    assert sp.current_net_monthly == make_config().finance.current_net_monthly
    assert sp.baseline_city == make_config().finance.baseline_city
