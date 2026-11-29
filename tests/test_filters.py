# tests/test_filters.py
from datetime import datetime, timedelta, timezone

import pytest
import yaml


def _real_exclusions() -> list[str]:
    raw = yaml.safe_load(open(EXAMPLE_CONFIG, encoding='utf-8'))
    return [e.lower() for e in raw['search']['titles_exclude']]

from src.config import SearchConfig
from src.filters import passes_mandatory_filters
from tests.conftest import make_job
from tests.conftest import EXAMPLE_CONFIG


@pytest.fixture
def search():
    return SearchConfig(
        alert_threshold=80,
        digest_threshold=55,
        digest_size=5,
        max_age_days=45,
        countries=["ES", "FR", "NL"],
        weights={"growth": 30, "passion": 25, "stack": 20, "money": 25},
        data_signals=["data", "analytics", "machine learning", "mlops",
                      " ml", "etl", "pipeline", "streaming", "warehouse"],
        role_signals=["engineer", "engineering", "developer"],
        # The real config.yml list: it is the one that must be validated, not a
        # list invented for the test.
        titles_exclude=_real_exclusions(),
        company_blacklist=["capgemini"],
    )


def test_matching_job_passes(search):
    passes, reason = passes_mandatory_filters(make_job(), search)
    assert passes is True
    assert reason == ""


def test_an_esn_permanent_posting_is_still_rejected_by_default(search):
    """Nobody accepts consultancies on permanent contracts: today's behaviour."""
    job = make_job(description="Mission chez l'un de nos clients.")

    passes, reason = passes_mandatory_filters(job, search)

    assert passes is False and reason == "esn:permanent"


def test_one_tolerant_account_lets_esn_postings_through_collection(search):
    """The safeguard is only there for the stage 1 bill: as soon as an account
    accepts consultancies on permanent contracts, the job enters the database
    and `hard_filter` decides, account by account."""
    job = make_job(description="Mission chez l'un de nos clients.")

    passes, reason = passes_mandatory_filters(job, search, esn_ok_cdi=True)

    assert passes is True and reason == ""


def test_rejects_country_outside_scope(search):
    passes, reason = passes_mandatory_filters(make_job(country="PL"), search)
    assert passes is False
    assert reason == "country:PL"


def test_accepts_unknown_country_when_remote(search):
    job = make_job(country=None, location="Remote", remote=True)
    passes, _ = passes_mandatory_filters(job, search)
    assert passes is True


def test_rejects_unknown_country_when_not_remote(search):
    job = make_job(country=None, location="Atlantis")
    passes, reason = passes_mandatory_filters(job, search)
    assert passes is False
    assert reason == "country:unknown"


def test_rejects_excluded_seniority_in_title(search):
    job = make_job(title="Head of Data Engineering")
    passes, reason = passes_mandatory_filters(job, search)
    assert passes is False
    assert reason == "seniority:head of"


def test_rejects_title_outside_scope(search):
    # A title neither explicitly excluded nor in scope.
    job = make_job(title="Technical Recruiter")
    passes, reason = passes_mandatory_filters(job, search)
    assert passes is False
    assert reason == "title:out_of_scope"


def test_rejects_blacklisted_company(search):
    job = make_job(company="Capgemini Engineering")
    passes, reason = passes_mandatory_filters(job, search)
    assert passes is False
    assert reason == "company:capgemini"


def test_rejects_stale_posting(search):
    old = datetime.now(timezone.utc) - timedelta(days=90)
    passes, reason = passes_mandatory_filters(make_job(posted_at=old), search)
    assert passes is False
    assert reason == "stale:90"


def test_accepts_posting_without_date(search):
    passes, _ = passes_mandatory_filters(make_job(posted_at=None), search)
    assert passes is True


def test_rejects_explicit_local_language_requirement(search):
    job = make_job(description="You must be fluent in German to join this team.")
    passes, reason = passes_mandatory_filters(job, search)
    assert passes is False
    assert reason == "language:german"


def test_rejects_native_level_requirement(search):
    job = make_job(description="Native Dutch speaker required.")
    passes, reason = passes_mandatory_filters(job, search)
    assert passes is False
    assert reason == "language:dutch"


def test_ambiguous_language_mention_passes(search):
    """A nice-to-have mention must not reject — the LLM will judge it."""
    job = make_job(description="German is a plus but not required.")
    passes, _ = passes_mandatory_filters(job, search)
    assert passes is True


def test_english_requirement_never_rejects(search):
    job = make_job(description="Fluent English is required.")
    passes, _ = passes_mandatory_filters(job, search)
    assert passes is True


def test_french_requirement_never_rejects(search):
    job = make_job(description="Fluent French is required.")
    passes, _ = passes_mandatory_filters(job, search)
    assert passes is True


def test_generic_title_is_rejected_for_a_plain_data_employer(search):
    job = make_job(title="Software Engineer", theme="data")
    passes, reason = passes_mandatory_filters(job, search)
    assert passes is False
    assert reason == "title:out_of_scope"


def test_generic_title_is_refused_even_at_a_music_company(search):
    """The employer's appeal does not make the position interesting: a software
    engineer without data stays off trajectory."""
    job = make_job(title="Software Engineer", theme="music")
    passes, _ = passes_mandatory_filters(job, search)
    assert passes is False


def test_generic_title_is_accepted_at_a_football_company(search):
    job = make_job(title="Backend Developer", theme="football")
    passes, _ = passes_mandatory_filters(job, search)
    assert passes is True


def test_seniority_exclusions_still_apply_to_passion_themes(search):
    job = make_job(title="Head of Engineering", theme="music")
    passes, reason = passes_mandatory_filters(job, search)
    assert passes is False
    assert reason == "seniority:head of"


def test_remote_job_in_a_known_foreign_country_is_rejected(search):
    """The remote escape hatch must only apply to a genuinely unknown country."""
    job = make_job(country="AU", location="Australia", remote=True, theme="music")
    passes, reason = passes_mandatory_filters(job, search)
    assert passes is False
    assert reason == "country:AU"


@pytest.mark.parametrize("job_title", [
    "Data Engineer Internship",
    "Internship - Data Platform",
    "Stage Data Engineer",
    "Alternance - Data Management",
    "Alternant Data Engineer",
    "Data Engineer Apprenticeship",
    "Apprentice Data Engineer",
    "Werkstudent Data Engineering",
    "Praktikum Data Engineering",
    "Graduate Data Engineer",
    "Data Engineer Trainee",
    "Data Engineer - Stagiaire",
])
def test_entry_level_postings_are_rejected(search, job_title):
    """He has a master's degree and three years of experience: these jobs are
    structurally off topic, not just poorly rated."""
    passes, reason = passes_mandatory_filters(make_job(title=job_title), search)
    assert passes is False, f"{job_title!r} ne devrait pas passer"
    assert reason.startswith("seniority:")


@pytest.mark.parametrize("job_title", [
    "Data Engineer, Staging Platform",
    "Senior Data Engineer",
    "Data Engineer - Internal Tools",
])
def test_legitimate_titles_are_not_caught_by_the_entry_level_filter(search, job_title):
    """'staging' contains 'stage', 'internal' contains 'intern': the filter
    must not bite on them."""
    passes, _ = passes_mandatory_filters(make_job(title=job_title), search)
    assert passes is True, f"{job_title!r} devrait passer"


@pytest.mark.parametrize("job_title", [
    "Data Engineer",
    "Senior Data Engineer",
    "Analytics Engineer",
    "Machine Learning Engineer",
    "MLOps Engineer",
    "Senior software engineer - Data Platform",
    "Backend Engineer, Data Pipelines",
    "Software Engineer — Data Infrastructure",
    "Streaming Data Developer",
])
def test_data_flavoured_engineering_roles_pass(search, job_title):
    passes, reason = passes_mandatory_filters(make_job(title=job_title), search)
    assert passes is True, f"{job_title!r} rejete pour {reason}"


@pytest.mark.parametrize("job_title", [
    "Software Engineer",
    "Senior Software Engineer",
    "Backend Engineer",
    "Platform Engineer",
    "Full Stack Engineer",
    "Site Reliability Engineer",
])
def test_plain_software_roles_are_out_of_scope(search, job_title):
    """Without data in the title, it is not his trajectory."""
    passes, reason = passes_mandatory_filters(make_job(title=job_title), search)
    assert passes is False, f"{job_title!r} ne devrait pas passer"
    assert reason == "title:out_of_scope"


def test_a_data_role_that_is_not_engineering_is_out_of_scope(search):
    """Data Analyst does contain 'data', but it is not an engineering position
    and it would not make him progress."""
    passes, reason = passes_mandatory_filters(make_job(title="Data Analyst"), search)
    assert passes is False
    assert reason == "title:out_of_scope"


def test_a_data_flavoured_role_passes_at_a_music_company(search):
    """What passes at a music company is a specialised or data position, not a
    generic title."""
    job = make_job(title="Senior Data Engineer", theme="music")
    passes, _ = passes_mandatory_filters(job, search)
    assert passes is True


def test_a_non_engineering_role_is_rejected_even_at_a_music_company(search):
    job = make_job(title="Marketing Manager", theme="music")
    passes, _ = passes_mandatory_filters(job, search)
    assert passes is False


@pytest.mark.parametrize("theme", ["data", "music", "football", "prestige"])
def test_a_plain_software_role_is_refused_everywhere(search, theme):
    """Even at an employer that attracts him: without data, it is not his
    trajectory."""
    job = make_job(title="Senior Software Engineer", theme=theme)
    passes, reason = passes_mandatory_filters(job, search)
    assert passes is False, f"theme {theme}"
    assert reason == "title:out_of_scope"


@pytest.mark.parametrize("job_title", [
    "Computer Vision Engineer",
    "Senior Backend Engineer, Search",
    "Infrastructure Engineer",
    "Distributed Systems Engineer",
])
def test_a_specialised_engineering_role_passes_at_a_passion_employer(search, job_title):
    """These companies rarely name a position 'data engineer', but a computer
    vision position at a football publisher stays within his trajectory."""
    passes, _ = passes_mandatory_filters(make_job(title=job_title, theme="football"), search)
    assert passes is True, f"{job_title!r} rejete"


@pytest.mark.parametrize("job_title", ["Computer Vision Engineer", "Infrastructure Engineer"])
def test_the_same_specialised_role_needs_data_outside_passion_themes(search, job_title):
    passes, _ = passes_mandatory_filters(make_job(title=job_title, theme="data"), search)
    assert passes is False


@pytest.mark.parametrize("place", [
    "Remote (North America)",
    "Remote - Americas",
    "Remote, APAC",
    "Remote (LATAM)",
    "US Remote",
])
def test_a_remote_role_scoped_to_another_continent_is_rejected(search, place):
    """The 'unknown country but remote' loophole let through positions
    explicitly reserved for another continent."""
    job = make_job(country=None, location=place, remote=True)
    passes, reason = passes_mandatory_filters(job, search)
    assert passes is False, f"{place!r} devrait etre rejete"
    assert reason.startswith("region:")


@pytest.mark.parametrize("place", ["Remote - Europe", "Remote (EMEA)", "Remote"])
def test_a_remote_role_open_to_europe_is_kept(search, place):
    job = make_job(country=None, location=place, remote=True)
    passes, _ = passes_mandatory_filters(job, search)
    assert passes is True, f"{place!r} devrait passer"


def test_a_title_starting_with_a_padded_signal_is_in_scope(search):
    """" ml" means "this token": without padding, "ML Engineer" was rejected.

    The hole was invisible in the stats: "MLOps Engineer" and "Machine Learning
    Engineer" passed, only titles starting with ML fell.
    """
    passes, reason = passes_mandatory_filters(
        make_job(title="ML Engineer"), search
    )
    assert passes is True, reason


def test_padding_does_not_turn_html_into_a_data_signal(search):
    passes, reason = passes_mandatory_filters(
        make_job(title="HTML Developer"), search
    )
    assert passes is False
    assert reason == "title:out_of_scope"


def test_french_engineering_titles_are_in_scope():
    """titles_exclude is bilingual: role_signals must be too."""
    import yaml

    raw = yaml.safe_load(open(EXAMPLE_CONFIG, encoding="utf-8"))["search"]
    real = SearchConfig(
        alert_threshold=raw["alert_threshold"],
        digest_threshold=raw["digest_threshold"],
        digest_size=5, max_age_days=45,
        countries=[c.upper() for c in raw["countries"]],
        weights=raw["weights"],
        data_signals=[s.lower() for s in raw["data_signals"]],
        role_signals=[s.lower() for s in raw["role_signals"]],
        titles_exclude=[t.lower() for t in raw["titles_exclude"]],
        company_blacklist=[],
    )
    for title in ("Ingénieur Data", "Ingenieur Données", "Ingénieur Données"):
        passes, reason = passes_mandatory_filters(make_job(title=title), real)
        assert passes is True, f"{title} rejete pour {reason}"


def test_a_naive_posted_at_does_not_raise(search):
    """A board without a time zone must not make the job disappear.

    The exception was swallowed by the collection loop: the ad was never saved,
    so retried and re-broken at every cycle, without ever appearing in /stats.
    """
    job = make_job(posted_at=datetime.now() - timedelta(days=1))
    passes, reason = passes_mandatory_filters(job, search)
    assert passes is True, reason


def test_a_naive_posted_at_is_still_aged_out(search):
    job = make_job(posted_at=datetime.now() - timedelta(days=400))
    passes, reason = passes_mandatory_filters(job, search)
    assert passes is False
    assert reason.startswith("stale:")


class TestAiAndSpecialisedTitles:
    """Titles measured as wrongly rejected at Datadog and Anthropic Paris.

    These are real titles from 2026-09-09, not invented examples: they belong
    in the suite because they actually failed. Before the repair, 12 of 84
    French openings across Datadog, Anthropic and Databricks passed the title
    filter; Anthropic Paris scored zero.
    """

    def scope(self, title, theme="prestige"):
        from src.filters import _title_in_scope
        from src.models import Job
        job = Job(source="greenhouse", url="u", title=title, company="c",
                  location="Paris", country="FR", description="",
                  posted_at=None, theme=theme)
        return _title_in_scope(job, _search())

    def test_ai_titles_pass(self):
        """Checked on an ordinary theme: these must pass on the AI word alone."""
        assert self.scope("Applied AI Engineer, Enterprise", theme="data")
        assert self.scope("Senior AI Engineer - Notebooks", theme="data")
        assert self.scope("AI Research Scientist", theme="data")
        assert self.scope("Manager I, Engineering - AI Developer Products", theme="data")

    def test_ai_never_matches_a_longer_word(self):
        """The reason "ai" cannot be a bare substring.

        Airbus is configured, and its board is full of aircraft engineering.
        A substring match would pull the whole of avionics into a data search.

        Checked on an ordinary theme, where a data word is required: at a
        prestige employer these titles pass on the engineering exception
        instead, which is a separate decision measured in its own test.
        """
        assert not self.scope("Aircraft Structures Engineer", theme="data")
        assert not self.scope("Airline Operations Engineer", theme="data")
        assert not self.scope("Maintenance Engineer", theme="data")

    def test_ai_with_a_separator_still_matches(self):
        assert self.scope("Applied AI/ML Product Analytics Engineer", theme="data")
        assert self.scope("GenAI Engineer", theme="data")

    def test_scientist_is_an_engineering_role_at_these_employers(self):
        assert self.scope("Senior Applied Scientist - AI Platform")

    def test_specialisations_that_are_data_roles_in_practice(self):
        assert self.scope("Senior Software Engineer - Distributed Systems")
        assert self.scope("Staff Engineer, Compute")
        assert self.scope("Manager I, Engineering - Observability Pipelines")

    def test_a_specialised_engineering_title_passes_at_a_prestige_employer(self):
        """Anthropic Paris had two engineering roles and no data word in either."""
        assert self.scope("Forward Deployed Engineer")
        assert self.scope("Applied AI Architect, Partnerships")

    def test_the_same_title_is_refused_at_an_ordinary_employer(self):
        """The exception is about where the year is spent, not the wording."""
        assert not self.scope("Forward Deployed Engineer", theme="data")

    def test_a_generic_title_is_refused_even_at_a_prestige_employer(self):
        """Hundreds of them exist, and none of them moves him forward."""
        assert not self.scope("Senior Software Engineer")
        assert not self.scope("Full Stack Engineer")
        assert not self.scope("Web Developer")

    def test_a_non_engineering_title_is_still_refused(self):
        assert not self.scope("Enterprise Account Executive")
        assert not self.scope("Communications Lead, France")


def _search():
    """The real config, so these tests fail when config.yml drifts."""
    import os
    os.environ.setdefault("TELEGRAM_TOKEN", "t")
    os.environ.setdefault("TELEGRAM_CHAT_ID", "42")
    from src.config import load_config
    return load_config(EXAMPLE_CONFIG).search


class TestFrenchLeadTitles:
    """"Tech Lead Data" is a French-market convention.

    It stayed invisible while the corpus was American, and appeared the day
    Welcome to the Jungle, Free-Work and Phenom joined: 16 French openings on
    2026-09-10, at Hermès, La Banque Postale, Rexel and Orange among others.
    """

    def scope(self, title, theme="data"):
        from src.filters import _title_in_scope
        from src.models import Job
        job = Job(source="wttj", url="u", title=title, company="c",
                  location="Paris", country="FR", description="",
                  posted_at=None, theme=theme)
        return _title_in_scope(job, _search())

    def test_french_lead_titles_pass(self):
        assert self.scope("Tech Lead Data – Python F/H")
        assert self.scope("Tech Lead Big Data (F/H)")
        assert self.scope("Data Platform Lead")
        assert self.scope("Lead Data & IA - F/H")
        assert self.scope("Expert Big Data Confirmé (Cloudera)")

    def test_a_lead_without_a_data_word_is_still_refused(self):
        """The noise these two words bring is what the data signal holds back."""
        assert not self.scope("Area Lead, South Europe")
        assert not self.scope("Communications Lead, France")
        assert not self.scope("Partnerships Lead (EMEA)")


class TestWeakRoleSignalsNeedADataWord:
    """"Lead" and "expert" name a role only next to a data word.

    Granting them the engineering exception would let "Communications Lead"
    through at a prestige employer — which is what happened, and what the
    existing scope test caught.
    """

    def scope(self, title, theme):
        from src.filters import _title_in_scope
        from src.models import Job
        job = Job(source="wttj", url="u", title=title, company="c",
                  location="Paris", country="FR", description="",
                  posted_at=None, theme=theme)
        return _title_in_scope(job, _search())

    def test_a_weak_role_with_a_data_word_passes_anywhere(self):
        assert self.scope("Tech Lead Data – Python F/H", "data")
        assert self.scope("Tech Lead Data – Python F/H", "prestige")

    def test_a_weak_role_alone_is_refused_even_at_a_prestige_employer(self):
        assert not self.scope("Communications Lead, France", "prestige")
        assert not self.scope("Area Lead, South Europe", "prestige")
        assert not self.scope("Partnerships Lead (EMEA)", "prestige")

    def test_a_strong_role_alone_still_earns_the_exception(self):
        """The distinction is between the two kinds of role word, not a retreat."""
        assert self.scope("Forward Deployed Engineer", "prestige")
        assert not self.scope("Forward Deployed Engineer", "data")


class TestTheTwoTracksAreNotFilteredAlike:
    """Broad on missions, tight on permanent roles.

    A mission is not taken for the trajectory it opens but for what it has you
    do for ten months, and the French market names its missions "Data Steward",
    "Product Owner Data", "Chef de projet Data" — none of which carries an
    engineering role word. Measured on 2026-09-13: demanding one rejected 37
    genuine data missions out of the 65 rejected on title.
    """

    def scope(self, title, contract, theme="data"):
        from src.filters import _title_in_scope
        from src.models import Job
        job = Job(source="freework", url="u", title=title, company="c",
                  location="Paris", country="FR", description="",
                  posted_at=None, theme=theme)
        job.contract = contract
        return _title_in_scope(job, _search())

    def test_a_mission_needs_only_a_data_word(self):
        for job_title in ("Data Steward Consumer Domain", "Product Owner Data Senior",
                      "Chef de projet Data", "Tech Lead Data - Databricks Azure"):
            assert self.scope(job_title, "contractor"), job_title

    def test_the_same_titles_are_refused_for_a_permanent_role(self):
        """A permanent role commits a trajectory, so its title must name an
        engineering job."""
        for job_title in ("Data Steward Consumer Domain", "Product Owner Data Senior",
                      "Chef de projet Data"):
            assert not self.scope(job_title, "permanent"), job_title

    def test_a_mission_without_a_data_word_is_still_refused(self):
        """Broad is not undiscriminating."""
        for job_title in ("Senior .NET C# / Azure / Blazor", "QA Engineer",
                      "AMOA confirme en energie"):
            assert not self.scope(job_title, "contractor"), job_title

    def test_french_ai_and_bi_titles_are_recognised(self):
        assert self.scope("Ingenieur IA Senior - Agents Autonomes", "contractor")
        assert self.scope("Senior BI Engineer - Power BI", "contractor")


def _search_esn(**overrides):
    """The fixture's config, with a consultancy list controlled by the test."""
    base = dict(
        alert_threshold=74, digest_threshold=55, digest_size=5, max_age_days=45,
        countries=["FR"],
        weights={"growth": 32, "stack": 34, "passion": 18, "money": 12, "housing": 4},
        data_signals=["data", "analytics"], role_signals=["engineer"],
        titles_exclude=[], company_blacklist=[], esn=[],
    )
    base.update(overrides)
    return SearchConfig(**base)


def test_an_esn_offering_a_permanent_job_is_rejected():
    search = _search_esn(esn=["cgi", "alten"])
    job = make_job(company="CGI France", contract="permanent")
    ok, reason = passes_mandatory_filters(job, search)
    assert not ok
    assert reason == "esn:permanent"


def test_the_same_esn_offering_a_mission_passes():
    """A contract is normally found through an intermediary."""
    search = _search_esn(esn=["cgi", "alten"])
    job = make_job(company="CGI France", contract="contractor")
    ok, reason = passes_mandatory_filters(job, search)
    assert ok, reason


def test_an_unknown_company_describing_a_staffing_role_is_rejected():
    search = _search_esn(esn=[])
    job = make_job(company="Boite Inconnue", contract="permanent",
                   description="Pour l'un de nos clients, un acteur du retail.")
    ok, reason = passes_mandatory_filters(job, search)
    assert not ok
    assert reason == "esn:permanent"


def test_a_product_company_still_passes():
    search = _search_esn(esn=["cgi"])
    job = make_job(company="Doctolib", contract="permanent",
                   description="Rejoignez l'equipe data. Python, dbt, BigQuery.")
    ok, reason = passes_mandatory_filters(job, search)
    assert ok, reason
