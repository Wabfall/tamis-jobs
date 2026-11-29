"""Fixtures shared by the three-stage scoring tests (batch 4)."""
import dataclasses

from src.config import (CityCost, Config, FinanceConfig,
                        LLMConfig, PreferenceConfig, RSSConfig, SearchConfig,
                        TelegramConfig)
from src.user_prefs import ScoringPrefs
from src.users import OWNER_USER_ID, UserRepository
from tests.user_fixtures import make_user as _make_user

# The seven families, like config.yml: data_eng and autre wanted, the others at
# 22. `_families_from_penalty` (batch 3) refuses a scale that forgets one.
FAMILY_PENALTY = {"data_eng": 0, "autre": 0, "produit": 22, "analyse": 22,
                  "science": 22, "gouvernance": 22, "ops": 22}


def make_finance() -> FinanceConfig:
    return FinanceConfig(
        current_net_monthly=2400, baseline_city="barcelona",
        cities={"barcelona": CityCost(rent=1150, living=700, tax_rate=0.22),
                "paris": CityCost(rent=1500, living=900, tax_rate=0.25)},
    )


def make_search(**overrides) -> SearchConfig:
    values = dict(
        alert_threshold=74, digest_threshold=55, digest_size=5,
        max_age_days=45, countries=["FR", "ES"],
        weights={"growth": 32, "stack": 34, "passion": 18, "money": 12,
                 "housing": 4},
        data_signals=["data", "analytics"], role_signals=["engineer"],
        titles_exclude=["head of"], company_blacklist=[],
    )
    values.update(overrides)
    return SearchConfig(**values)


def make_config(**search_overrides) -> Config:
    return Config(
        telegram=TelegramConfig(token="t", chat_id="42"),
        search=make_search(**search_overrides),
        llm=LLMConfig(scoring_model="qwen/test", application_model="kimi/test"),
        finance=make_finance(),
        rss=RSSConfig(enabled=False, feeds=[]),
    )


# A neutral scale: three axes of equal weight, no penalty, no bonus, no filter.
# Only data_eng is "wanted" (penalty 0); families absent from the scale cost
# nothing. A job's score there is the mean of its three axes, which makes
# expected values computable by hand.
NEUTRAL = dict(
    weights={"growth": 1, "stack": 1, "passion": 1},
    seniority_penalty={}, tier_bonus={}, mission_terms={},
    work_mode_penalty={},
    preferences=PreferenceConfig(role_penalty={"data_eng": 0}),
    excluded_role_families=[], contracts=["permanent", "contractor"],
    esn_ok_cdi=False, esn_ok_freelance=True, languages=[],
    stack_known=["python", "sql", "dbt", "bigquery"],
    stack_wanted=["airflow"],
    passion_sectors={"musique": 5, "football": 5},
    years_experience=4, min_salary_cdi=None,
    # The declared financial situation (amendment no. 2, point 14): that of
    # `make_finance`, so that `personal_finance` changes nothing by default.
    current_net_monthly=2400, baseline_city="barcelona",
    remote_residence_city=None,
    refine_threshold=50, alert_threshold=74, digest_threshold=55,
    profile_text="PROFIL DE TEST",
    # Schema v2: no country, title or company constraint, so that each test
    # only filters what it asks for.
    title_exclude=[], countries=[], companies_blocked=[],
)


def make_sp(**overrides) -> ScoringPrefs:
    base = ScoringPrefs.from_config(make_config())
    return dataclasses.replace(base, **{**NEUTRAL, **overrides})


def make_user(db, email: str, *, budget: float | None = None):
    """A test account, with its LLM cap if one wants to force it."""
    repo = UserRepository(db)
    user = _make_user(db, email, email.split("@")[0])
    if budget is not None:
        repo.set_budget(user.id, budget)
        user = repo.get(user.id)
    return user


def owner(db):
    """User #1, created by batch 1's migration 1 in every database."""
    user = UserRepository(db).get(OWNER_USER_ID)
    assert user is not None, "la migration 1 du lot 1 doit creer le compte n°1"
    return user


def mark_saved(db, *users) -> None:
    """Records that these accounts saved their preferences form.

    An account is served only once `user_prefs.saved_at` is set. Tests that
    pin `load_scoring_prefs` to a fake scale still need their accounts served:
    this writes the default document, so the scale in force stays the test's.
    """
    from src import user_prefs
    for user in users:
        user_prefs.save(db, user.id, user_prefs.UserPreferences())
        # Backdated: a later save in the same test must change the gate's
        # marker, which has a one-second resolution.
        with db._conn() as conn:
            conn.execute("UPDATE user_preferences SET updated_at = ? "
                         "WHERE user_id = ?", ("2020-01-01T00:00:00+00:00",
                                               user.id))


def saved_user(db, email: str, **kwargs):
    """`make_user`, for an account that already saved its preferences."""
    user = make_user(db, email, **kwargs)
    mark_saved(db, user)
    return user


def saved_owner(db):
    """`owner`, with its saved document (a real start prefills it)."""
    user = owner(db)
    mark_saved(db, user)
    return user
