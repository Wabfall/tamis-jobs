"""The search plan (batch 5 of open preferences).

From preferences to queries: terms, places, contracts, merging, quotas and
rotation; then the cycle that hands the plan to the sources, the pre-LLM gate,
the preview estimate and the non-regression measure of account #1.
"""
import dataclasses
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest

from src import personal_scoring, search_plan
from src.config import load_config
from src.database import Database
from src.main import plan_cycle, run_collect_cycle
from src.search_plan import Settings, Wish, build_plan, select, title_wanted
from src.sources.base import BaseSource
from src.user_prefs import ScoringPrefs
from src.users import UserRepository
from tests.conftest import make_job, make_query
from tests.scoring_fixtures import (make_finance, make_search, make_sp, saved_owner, saved_user)
from tests.test_cycle import StubNotifier
from tests.conftest import EXAMPLE_CONFIG

ALL = Settings(quotas={"wttj": 50, "francetravail": 50,
                       "freework:contractor": 50, "freework:permanent": 50,
                       "jobspy:linkedin": 50, "jobspy:indeed": 50},
               board_terms=2,
               prices={"input": 0.09, "output": 0.55})


def zone(place, bonus=10, radius_km=0, excluded=False):
    return {"place": place, "radius_km": radius_km, "bonus": bonus,
            "excluded": excluded}


def sp_with(**changes):
    """Minimal preferences: one role, France, both contracts."""
    base = dict(jobs=["data_engineer"], custom_jobs=[], countries=["FR"],
                contracts=["permanent", "contractor"], zones_only=False)
    zones = changes.pop("zones", [])
    sp = make_sp(**{**base, **changes})
    sp.preferences = dataclasses.replace(sp.preferences, zones=zones)
    return sp


def wish(user_id=1, **changes):
    return search_plan.wish_of(user_id, sp_with(**changes))


def by_source(plan, source):
    return [q for q in plan if q.source == source]


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "plan.db"))


@pytest.fixture
def real_config(monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    return load_config(EXAMPLE_CONFIG)


# --- terms -------------------------------------------------------------------

def test_terms_are_the_catalogue_searches_then_the_free_job_titles():
    w = wish(jobs=["data_engineer", "data_architect"],
             custom_jobs=[{"label": "Rust", "keywords": ["rust"], "family": "autre"}])

    assert w.terms == ("data engineer", "ingénieur data", "architecte data",
                       "data architect", "Rust")
    # The main term: the first `search` of each role.
    assert w.primary == ("data engineer", "architecte data", "Rust")




def test_an_account_without_jobs_asks_nothing():
    assert build_plan([wish(jobs=[])], ALL) == []


def test_only_collected_countries_are_searched(monkeypatch):
    """A country can be chosen before collection covers it."""
    monkeypatch.setattr(search_plan, "COLLECT_COUNTRIES", ("FR",))
    w = wish(countries=["ES", "IT"])

    assert w.countries == ()
    assert build_plan([w], ALL) == []








# --- places ------------------------------------------------------------------

def test_without_zones_only_the_national_sources_search_the_whole_country():
    plan = build_plan([wish(zones=[zone("fr:city:nantes", radius_km=50)])], ALL)

    for source in ("wttj", "francetravail", "freework:permanent",
                   "freework:contractor"):
        assert all(q.place is None and not q.depts for q in by_source(plan, source))














def test_an_excluded_zone_is_never_searched():
    w = wish(zones_only=True, zones=[zone("fr:city:lyon"),
                                     zone("fr:city:paris", excluded=True)])

    assert [z["place"] for z in w.zones] == ["fr:city:lyon"]


# --- contracts ---------------------------------------------------------------



# --- account #1 --------------------------------------------------------------





def test_the_owner_s_boards_get_the_two_terms_they_had(real_config):
    w = search_plan.wish_of(1, ScoringPrefs.from_config(real_config))

    assert search_plan.board_terms([w], real_config.board_search_terms) == [
        "data engineer", "analytics engineer"]




# --- quotas and rotation -----------------------------------------------------

def _stats(**rows):
    return {key: {"last_run_at": at.isoformat(), "runs": runs, "passed": passed,
                  "source": "wttj"}
            for key, (at, runs, passed) in rows.items()}


def test_the_quota_holds_and_a_never_run_query_comes_first():
    a, b, c = (make_query(term=t) for t in ("a", "b", "c"))
    now = datetime(2026, 10, 9, 12, tzinfo=timezone.utc)
    stats = {a.key: _stats(x=(now - timedelta(hours=6), 1, 0))["x"],
             b.key: _stats(x=(now - timedelta(hours=12), 1, 0))["x"]}

    chosen = select([a, b, c], stats, Settings(quotas={"wttj": 2}), now=now)

    assert [q.term for q in chosen] == ["c", "b"]


def test_the_most_wanted_query_goes_first():
    alone = make_query(term="a", users=(1,))
    shared = make_query(term="b", users=(1, 2))

    chosen = select([alone, shared], {}, Settings(quotas={"wttj": 1}))

    assert chosen == [shared]


def test_an_account_alone_on_its_queries_still_gets_its_turn():
    """Shared queries filling the quota starved every single-account query:
    an account alone on Barcelona never reached LinkedIn (2026-11-29)."""
    shared = [make_query(term=f"s{i}", users=(1, 2)) for i in range(5)]
    alone = [make_query(term=f"b{i}", users=(7,)) for i in range(3)]

    chosen = select(shared + alone, {}, Settings(quotas={"wttj": 4}))

    terms = [q.term for q in chosen]
    assert len(terms) == 4
    assert sum(t.startswith("b") for t in terms) == 2
    assert sum(t.startswith("s") for t in terms) == 2


def test_a_query_that_brings_offers_comes_back_more_often():
    """"data engineer" in Paris does not wait for the turn of a barren query."""
    now = datetime(2026, 10, 9, 12, tzinfo=timezone.utc)
    profitable, sterile = make_query(term="a"), make_query(term="b")
    stats = {profitable.key: _stats(x=(now - timedelta(hours=6), 4, 40))["x"],
             sterile.key: _stats(x=(now - timedelta(hours=24), 4, 0))["x"]}

    chosen = select([profitable, sterile], stats, Settings(quotas={"wttj": 1}),
                      now=now)

    assert chosen == [profitable]


def test_rotation_covers_the_plan_over_cycles(db):
    plan = [make_query(term=f"t{i}") for i in range(5)]
    settings = Settings(quotas={"wttj": 2})
    seen = []
    for _ in range(3):
        chosen = select(plan, search_plan.run_stats(db), settings)
        search_plan.record_runs(db, chosen, Counter())
        seen += [q.term for q in chosen]

    assert set(seen) == {f"t{i}" for i in range(5)}
    assert search_plan.coverage_cycles(plan, settings) == {"wttj": 3}


def test_runs_and_outcomes_are_kept_per_query(db):
    q = make_query(place="fr:city:nantes", radius_km=40)
    search_plan.record_runs(db, [q], Counter({q.key: 12}))
    search_plan.record_runs(db, [q], Counter({q.key: 8}))
    search_plan.record_outcomes(db, Counter({q.key: 5}), Counter({q.key: 2}))

    row = search_plan.run_stats(db)[q.key]
    assert (row["runs"], row["fetched"], row["last_fetched"]) == (2, 20, 8)
    assert (row["new"], row["passed"]) == (5, 2)
    assert row["place"] == "Nantes (44) +40 km"


# --- the pre-LLM gate --------------------------------------------------------

def test_a_title_must_name_one_of_the_jobs():
    sp = sp_with(jobs=["data_engineer"],
                 custom_jobs=[{"label": "Rust", "keywords": ["rust"], "family": "autre"}])

    assert title_wanted("Senior Data Engineering Lead (H/F)", sp)
    assert title_wanted("Ingénieur Data confirmé", sp)
    assert title_wanted("Développeur Rust", sp)
    assert not title_wanted("Développeur Java", sp)
    # At the start of a word: "trust" is not "rust".
    assert not title_wanted("Trust & Safety Analyst", sp)


def test_inclusive_writing_forms_do_not_hide_the_role():
    ai = sp_with(jobs=["ai_engineer"], custom_jobs=[])
    de = sp_with(jobs=["data_engineer"], custom_jobs=[])

    assert title_wanted("Ingénieur(e) IA / DevOps", ai)
    assert title_wanted("Ingénieur.e IA", ai)
    assert title_wanted("Ingénieur·e IA", ai)
    assert title_wanted("Développeur(se) IA", ai)
    assert title_wanted("Développeur·se data", de)
    assert title_wanted("Développeur(euse) data", de)
    assert title_wanted("Ingénieur-e data", de)
    for form in ("Ingénieur(e)s IA", "Ingénieur.e.s IA", "Ingénieur·e·s IA",
                 "Ingénieur/e IA", "Ingénieur (e) IA"):
        assert title_wanted(form, ai), form
    for form in ("Développeur(euse)s data", "Développeur/euse data",
                 "Développeur (se) data"):
        assert title_wanted(form, de), form
    # Not inclusive writing: nothing is stripped.
    assert not title_wanted("Data Engineer - E-commerce Manager", sp_with(
        jobs=[], custom_jobs=[{"label": "Engineer commerce", "keywords": [],
                               "family": "autre"}]))
    # A standalone "e" is a word, not a suffix.
    assert not title_wanted("Ingénieur e commerce", de)


def test_the_data_and_ai_titles_the_gate_was_losing_are_recognised():
    de = sp_with(jobs=["data_engineer", "data_architect", "data_platform_engineer",
                       "ai_engineer"], custom_jobs=[])

    for title in (
            "Ingénieur Développement Data / Big Data Spark (H/F)",
            "Ingénieur Python – Databricks / Dataiku DSS / Delta Lake",
            "Architecte Solutions Data - F/H - CDI",
            "EXPERT DATA - H/F",
            "Concepteur / Développeur Sénior Plateformes Data & IA",
            "Développeur Python IA - LLM / RAG / Agents IA - Lyon - Freelance (H/F)",
            "Ingénieur Python / FastAPI / IA - RAG & Recherche Vectorielle (F/H)"):
        assert title_wanted(title, de), title


def test_the_new_data_patterns_do_not_open_the_gate_to_other_trades():
    de = sp_with(jobs=["data_engineer"], custom_jobs=[])

    for title in ("Commercial grands comptes", "Chef de projet marketing",
                  "Infirmier de bloc", "Ragoutier"):
        assert not title_wanted(title, de), title


def test_a_custom_role_typed_with_inclusive_writing_still_matches():
    sp = sp_with(jobs=[], custom_jobs=[{"label": "Développeur(se) Python",
                                        "keywords": ["python backend"],
                                        "family": "autre"}])

    assert title_wanted("Développeur(se) Python H/F", sp)
    assert title_wanted("Développeur Python", sp)
    assert not title_wanted("Développeur Java", sp)


def test_an_account_without_jobs_does_not_constrain_titles():
    assert title_wanted("Boulanger", sp_with(jobs=[]))


def test_the_gate_reason_is_the_first_account_s():
    job = make_job(title="Développeur Java")
    account_list = [("n°1", sp_with()), ("autre", sp_with(title_exclude=["java"]))]

    assert personal_scoring.annotation_takers(job, account_list) == []
    assert personal_scoring.gate_reason(job, account_list) == "gate:metier"
    assert personal_scoring.gate_reason(job, account_list[::-1]) == "gate:metier"
    assert personal_scoring.gate_reason(job, []) == "gate:aucun_compte"


def test_the_gate_lets_through_what_one_account_wants():
    job = make_job(title="Data Engineer")
    account_list = [("n°1", sp_with(title_exclude=["data"])), ("autre", sp_with())]

    assert personal_scoring.annotation_takers(job, account_list) == ["autre"]


# --- catalogue boards --------------------------------------------------------

def test_a_passion_board_is_read_only_for_someone_with_that_passion():
    fan = Wish(1, (), (), ("FR",), (), False, frozenset({"permanent"}),
               frozenset({"football"}))
    other = dataclasses.replace(fan, sectors=frozenset({"sante"}))

    assert search_plan.board_wanted("football", "C", [fan])
    assert not search_plan.board_wanted("football", "C", [other])
    assert not search_plan.board_wanted("music", "B", [other])
    # S/A tier, data and prestige: shared.
    assert search_plan.board_wanted("music", "A", [other])
    assert search_plan.board_wanted("data", "C", [other])
    assert search_plan.board_wanted("prestige", "C", [other])
    assert not search_plan.board_wanted("data", "C", [])


# --- the estimate ------------------------------------------------------------

def test_a_shared_query_costs_each_requester_a_share():
    alone = make_query(term="a", users=(1,))
    shared = make_query(term="b", users=(1, 2))
    stats = {q.key: {"source": "wttj", "runs": 10, "passed": 20}
             for q in (alone, shared)}

    estimate_result = search_plan.estimate([alone, shared], 1, Settings(quotas={"wttj": 2}),
                               stats, unit_cost_eur=0.001)

    # 120 runs per month, 2 jobs per run: 240 + 240 / 2.
    assert estimate_result == {"queries": 2, "shared": 1, "offers_month": 360,
                   "cost_eur_month": 0.36}


def test_a_query_without_history_borrows_its_source_s_average():
    known, fresh_one = make_query(term="a"), make_query(term="b")
    stats = {known.key: {"source": "wttj", "runs": 4, "passed": 4}}

    estimate_result = search_plan.estimate([known, fresh_one], 1, Settings(quotas={"wttj": 1}),
                               stats, unit_cost_eur=0.0)

    # Quota 1 for 2 queries: 60 runs each, 1 job per run.
    assert estimate_result["offers_month"] == 120


def test_the_unit_cost_falls_back_to_the_model_price(db):
    cost = search_plan.annotation_unit_cost(db, {"input": 0.09, "output": 0.55})

    assert cost == pytest.approx((3000 * 0.09 + 400 * 0.55) / 1e6)


def test_the_collect_preview_counts_the_other_accounts(db, monkeypatch):
    monkeypatch.setattr(search_plan, "COLLECT_COUNTRIES", ("FR",))
    me = saved_owner(db)
    saved_user(db, "b@example.com")
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: sp_with())

    estimate_result = search_plan.collect_preview(
        db, me, sp_with(jobs=["data_engineer", "analytics_engineer"],
                         countries=["FR", "ES"]), ALL)

    assert estimate_result["queries"] > estimate_result["shared"] > 0
    assert estimate_result["countries_pending"] == ["ES"]
    assert estimate_result["exempt"] is True


# --- the cycle ---------------------------------------------------------------

class PlannedSource(BaseSource):
    plan_sources = ("wttj",)

    def __init__(self, jobs):
        self.name = "wttj"
        self._jobs = jobs
        self.use_queries([])

    async def fetch(self):
        out = []
        for q in self.queries:
            self.ran.append(q)
            for job in self._jobs:
                job.query = q.key
                out.append(job)
        return out


class Board(BaseSource):
    takes_terms = True

    def __init__(self, name, theme="data", tier="C"):
        self.name, self.theme, self.tier, self.catalog = name, theme, tier, True
        self._search_terms = ["data engineer"]
        self.fetched = False

    async def fetch(self):
        self.fetched = True
        return []


@pytest.fixture
def accounts(db, monkeypatch):
    saved_owner(db)
    per_account = {1: sp_with(passion_sectors={})}
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: per_account.get(uid, sp_with(jobs=[])))
    return per_account




def test_an_account_at_its_ceiling_leaves_the_plan(db, accounts, monkeypatch):
    UserRepository(db).set_budget_exempt(1, False)
    UserRepository(db).set_budget(1, 0.0)
    wttj = PlannedSource([])

    to_read = plan_cycle([wttj], db, Settings(quotas={"wttj": 5}), multi_user=False)

    assert wttj.queries == [] and to_read == []




async def test_the_multi_user_gate_refuses_a_title_nobody_wants(db, accounts):
    llm = _NoLLM()
    job = make_job(title="Développeur Java")

    await run_collect_cycle([_Fixed([job])], db, StubNotifier(), llm,
                            make_search(multi_user_scoring=True), make_finance(),
                            {}, paused=False)

    assert db.get_filter_reason(job.id) == "gate:metier"
    assert llm.annotated == []


class _Fixed(BaseSource):
    def __init__(self, jobs):
        self.name, self._jobs = "fixed", jobs

    async def fetch(self):
        return self._jobs


class _NoLLM:
    def __init__(self):
        self.annotated = []

    async def score_job(self, job, liked, disliked):
        from tests.test_cycle import high_score
        return high_score()

    async def annotate_job(self, job):
        self.annotated.append(job.id)
        return None, __import__("src.llm", fromlist=["Usage"]).Usage(0, 0, 0.0)


# --- the non-regression measure ----------------------------------------------



def _owner_db_with(db, real_config, jobs):
    from src import user_prefs
    user_prefs.ensure_owner_preferences(db, real_config, "")
    for job in jobs:
        db.save(job, filter_reason=None)










def test_market_shows_the_plan_and_its_sterile_queries():
    from src.bot import _plan_lines

    stats = {
        "a": {"source": "wttj", "term": "data engineer", "place": "France",
              "fetched": 120, "passed": 30},
        "b": {"source": "wttj", "term": "snowflake", "place": "France",
              "fetched": 40, "passed": 0},
    }

    lines = _plan_lines(stats)

    assert "wttj : 2 requête(s), 160 ramenées, 30 passées la porte" in lines[1]
    assert "snowflake @ France (40)" in lines[-1]
    assert _plan_lines({}) == []


# --- C#, C++ and .NET survive the punctuation fold ---------------------------

def _wanted(job_id, title):
    return title_wanted(title, sp_with(jobs=[job_id]))


@pytest.mark.parametrize("title", ["Développeur .NET Core", "Ingénieur C# / .NET",
                                   "Senior ASP.NET Developer"])
def test_dotnet_titles_are_wanted(title):
    assert _wanted("dotnet_developer", title)


@pytest.mark.parametrize("title", ["Commercial terrain", "Network Engineer",
                                   "Chef de cuisine", "Comptable"])
def test_dotnet_does_not_open_the_gate_to_other_titles(title):
    assert not _wanted("dotnet_developer", title)


def test_cpp_titles_are_wanted_and_others_are_not():
    assert _wanted("cpp_developer", "Développeur C++ embarqué")
    assert not _wanted("cpp_developer", "Comptable fournisseurs")
    assert not _wanted("cpp_developer", "Commercial terrain")


def test_node_and_next_keep_their_dot():
    assert search_plan._plain_title("Vue.js / Node.js / Next.js") == \
        "vue js node js next js"


def test_least_privilege_no_job_or_no_country_asks_for_nothing():
    """An account gets what it asked for, nothing by default: no country is
    no query (never "all eight collected countries"), no job is no query."""
    from types import SimpleNamespace
    base = dict(contracts=[], passion_sectors={}, custom_jobs=[],
                preferences=SimpleNamespace(zones=[]), zones_only=False)
    none = search_plan.wish_of(9, SimpleNamespace(countries=[], jobs=["data_engineer"], **base))
    assert none.countries == ()
    jobless = search_plan.wish_of(9, SimpleNamespace(countries=["FR"], jobs=[], **base))
    assert jobless.terms == ()
    assert search_plan.build_plan([none, jobless], search_plan.Settings()) == []


def test_least_privilege_reaches_the_annotation_gate_and_the_score():
    """No job or no country: the account takes, and pays for, no offer."""
    from src import user_prefs
    from src.personal_scoring import hard_filter, pre_llm_reason
    from tests.conftest import make_job
    job = make_job(title="Data Engineer", location="Nantes", country="FR")
    jobless = user_prefs.to_scoring(user_prefs.UserPreferences(countries=["FR"]))
    countryless = user_prefs.to_scoring(user_prefs.UserPreferences(
        jobs=["data_engineer"], countries=[]))
    wants = user_prefs.to_scoring(user_prefs.UserPreferences(
        jobs=["data_engineer"], countries=["FR"]))
    assert pre_llm_reason(job, jobless) == "aucun_metier"
    assert hard_filter(job, countryless) == "aucun_pays"
    assert pre_llm_reason(job, wants) is None
