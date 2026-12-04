import pytest

from src.config import CityCost, FinanceConfig, SearchConfig
from src.database import Database
from src.llm import ScoreResult
from src.main import run_collect_cycle
from src.sources.base import BaseSource
from tests.conftest import make_job


class StubSource(BaseSource):
    def __init__(self, name, jobs=None, error=None):
        self.name = name
        self._jobs = jobs or []
        self._error = error

    async def fetch(self):
        if self._error:
            raise self._error
        return self._jobs


class StubNotifier:
    def __init__(self):
        self.alerts = []
        self.errors = []
        self.events = []

    async def send_alert(self, job):
        self.alerts.append(job)

    async def send_error(self, text):
        self.errors.append(text)

    async def send_source_event(self, event, name, error="", alternatives=None):
        self.events.append((event, name, error, alternatives))


class StubLLM:
    def __init__(self, result=None):
        self._result = result
        self.calls = []

    async def score_job(self, job, liked, disliked):
        self.calls.append(job.id)
        return self._result


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "t.db"))


@pytest.fixture
def search():
    return SearchConfig(
        alert_threshold=80, digest_threshold=55, digest_size=5, max_age_days=45,
        countries=["FR", "ES"],
        weights={"growth": 30, "passion": 25, "stack": 20, "money": 25},
        data_signals=["data", "analytics"], role_signals=["engineer"],
        titles_exclude=["head of"],
        company_blacklist=[],
    )


@pytest.fixture
def finance():
    return FinanceConfig(
        current_net_monthly=2400, baseline_city="barcelona",
        cities={"barcelona": CityCost(rent=1150, living=700, tax_rate=0.22)},
    )


def high_score():
    return ScoreResult(growth=95, passion=95, stack=95, summary="Excellent.",
                       risks=[], language_required="en", seniority_fit="match")


def low_score():
    return ScoreResult(growth=30, passion=10, stack=40, summary="Bof.",
                       risks=[], language_required="en", seniority_fit="over")


async def test_high_scoring_job_triggers_an_alert(db, search, finance):
    notifier, llm = StubNotifier(), StubLLM(high_score())
    await run_collect_cycle([StubSource("s", [make_job()])], db, notifier, llm,
                            search, finance, {}, paused=False)

    assert len(notifier.alerts) == 1
    assert db.get_by_id(make_job().id).alerted is True


async def test_low_scoring_job_is_stored_without_alerting(db, search, finance):
    notifier, llm = StubNotifier(), StubLLM(low_score())
    await run_collect_cycle([StubSource("s", [make_job()])], db, notifier, llm,
                            search, finance, {}, paused=False)

    assert notifier.alerts == []
    assert db.get_by_id(make_job().id).score is not None


async def test_filtered_job_never_reaches_the_llm(db, search, finance):
    notifier, llm = StubNotifier(), StubLLM(high_score())
    job = make_job(title="Head of Data Engineering")

    await run_collect_cycle([StubSource("s", [job])], db, notifier, llm,
                            search, finance, {}, paused=False)

    assert llm.calls == []
    assert notifier.alerts == []


async def test_a_failing_source_does_not_stop_the_others(db, search, finance):
    notifier, llm = StubNotifier(), StubLLM(high_score())
    sources = [
        StubSource("broken", error=RuntimeError("boom")),
        StubSource("working", [make_job()]),
    ]

    await run_collect_cycle(sources, db, notifier, llm, search, finance, {},
                            paused=False)

    assert len(notifier.alerts) == 1
    # An isolated failure no longer notifies: it announces itself when the
    # threshold is crossed.
    assert notifier.events == []
    assert db.get_state("source_health")


async def test_blocked_aggregator_does_not_notify(db, search, finance):
    from src.sources.base import SourceBlocked

    notifier, llm = StubNotifier(), StubLLM(high_score())
    await run_collect_cycle([StubSource("jobspy", error=SourceBlocked("429"))],
                            db, notifier, llm, search, finance, {}, paused=False)

    assert notifier.errors == []


async def test_already_known_job_is_not_rescored(db, search, finance):
    job = make_job()
    db.save(job, filter_reason=None)

    notifier, llm = StubNotifier(), StubLLM(high_score())
    await run_collect_cycle([StubSource("s", [job])], db, notifier, llm,
                            search, finance, {}, paused=False)

    assert llm.calls == []


async def test_llm_failure_stores_the_job_as_failed(db, search, finance):
    notifier, llm = StubNotifier(), StubLLM(None)
    await run_collect_cycle([StubSource("s", [make_job()])], db, notifier, llm,
                            search, finance, {}, paused=False)

    assert notifier.alerts == []
    assert db.get_recent() == []  # stored with a filter_reason, so excluded


async def test_pause_suppresses_alerts_but_not_collection(db, search, finance):
    notifier, llm = StubNotifier(), StubLLM(high_score())
    await run_collect_cycle([StubSource("s", [make_job()])], db, notifier, llm,
                            search, finance, {}, paused=True)

    assert notifier.alerts == []
    assert db.get_by_id(make_job().id) is not None


async def test_health_stats_are_recorded_per_source(db, search, finance):
    health = {}
    notifier, llm = StubNotifier(), StubLLM(high_score())

    await run_collect_cycle(
        [StubSource("ok_source", [make_job()]),
         StubSource("bad_source", error=RuntimeError("boom"))],
        db, notifier, llm, search, finance, health, paused=False,
    )

    assert health["ok_source"]["ok"] is True
    assert health["bad_source"]["ok"] is False


class FlakyLLM:
    """Fails the first time it sees a job, succeeds afterwards."""

    def __init__(self, result):
        self._result = result
        self.calls = []

    async def score_job(self, job, liked, disliked):
        self.calls.append(job.id)
        return None if len(self.calls) == 1 else self._result


class ExplodingLLM:
    """Raises on the first job, like a rate-limited API would."""

    def __init__(self, result):
        self._result = result
        self.calls = []

    async def score_job(self, job, liked, disliked):
        self.calls.append(job.id)
        if len(self.calls) == 1:
            raise RuntimeError("rate limited")
        return self._result


async def test_llm_failure_is_retried_on_the_next_cycle(db, search, finance):
    """A cycle that could not reach the model must not blacklist the job.

    job.id is derived from source+url, so a stored llm_failed row would make
    db.exists() true forever and the posting would never be scored again.
    """
    notifier, llm = StubNotifier(), FlakyLLM(high_score())
    job = make_job()

    await run_collect_cycle([StubSource("s", [job])], db, notifier, llm,
                            search, finance, {}, paused=False)
    assert notifier.alerts == []

    await run_collect_cycle([StubSource("s", [make_job()])], db, notifier, llm,
                            search, finance, {}, paused=False)

    assert len(llm.calls) == 2, "the job was never reconsidered"
    assert len(notifier.alerts) == 1
    assert db.get_by_id(job.id).score is not None


async def test_api_error_on_one_job_does_not_abandon_the_batch(db, search, finance):
    notifier, llm = StubNotifier(), ExplodingLLM(high_score())
    # Distinct openings: same company + title + city would be merged by dedup.
    # Distinct openings that both clear the title filter: identical company +
    # title + city would otherwise be merged by dedup into a single job.
    jobs = [make_job(url="https://a", title="Data Engineer"),
            make_job(url="https://b", title="Senior Data Engineer")]

    await run_collect_cycle([StubSource("s", jobs)], db, notifier, llm,
                            search, finance, {}, paused=False)

    assert len(llm.calls) == 2, "the second job was skipped after the first raised"
    assert len(notifier.alerts) == 1


class AlwaysExplodingLLM:
    """Fails on every ad, without ever recovering."""

    async def score_job(self, job, liked, disliked):
        raise RuntimeError("boom")


async def test_a_posting_that_blows_up_is_recorded_not_dropped(db, search, finance):
    """Unsaved, the job was re-collected and re-broken at every cycle,
    indefinitely, without appearing anywhere in /stats."""
    job = make_job()
    await run_collect_cycle([StubSource("s", [job])], db, StubNotifier(),
                            AlwaysExplodingLLM(), search, finance, {}, paused=False)

    assert db.exists(job.id) is True
    assert db.get_filter_reason(job.id) == "error"


async def test_a_recorded_failure_is_retried_on_the_next_cycle(db, search, finance):
    job = make_job()
    await run_collect_cycle([StubSource("s", [job])], db, StubNotifier(),
                            AlwaysExplodingLLM(), search, finance, {}, paused=False)

    llm = StubLLM(high_score())
    await run_collect_cycle([StubSource("s", [make_job()])], db, StubNotifier(),
                            llm, search, finance, {}, paused=False)

    assert llm.calls == [job.id]
    assert db.get_filter_reason(job.id) is None


async def test_a_stored_failure_is_retried_without_its_source(db, search, finance):
    """A rotating search may never bring an offer back: the failure is
    retried from the database (users audit, 2026-11-30)."""
    job = make_job()
    await run_collect_cycle([StubSource("s", [job])], db, StubNotifier(),
                            AlwaysExplodingLLM(), search, finance, {}, paused=False)

    llm = StubLLM(high_score())
    await run_collect_cycle([StubSource("s", [])], db, StubNotifier(),
                            llm, search, finance, {}, paused=False)

    assert llm.calls == [job.id]
    assert db.get_filter_reason(job.id) is None


async def test_a_stored_failure_too_old_is_left_alone(db, search, finance):
    from datetime import datetime, timedelta, timezone
    job = make_job(posted_at=datetime.now(timezone.utc)
                   - timedelta(days=search.max_age_days + 5))
    db.save(job, filter_reason="error")

    llm = StubLLM(high_score())
    await run_collect_cycle([StubSource("s", [])], db, StubNotifier(),
                            llm, search, finance, {}, paused=False)

    assert llm.calls == []
    assert db.get_filter_reason(job.id) == "error"


async def test_a_genuine_rejection_is_not_retried(db, search, finance):
    """Only failures on our side are retried, not judgements."""
    job = make_job(country="US")
    llm = StubLLM(high_score())
    for _ in range(2):
        await run_collect_cycle([StubSource("s", [make_job(country="US")])], db,
                                StubNotifier(), llm, search, finance, {},
                                paused=False)

    assert llm.calls == []
    assert db.get_filter_reason(job.id) == "country:US"


# --- building the sources ----------------------------------------------------


def test_smartrecruiters_receives_a_title_filter(search):
    """Without it, the detail query budget goes on ads the filter rejects, and
    the relevant jobs are scored without a description."""
    from src.config import CompanyRef, Config, LLMConfig
    from src.config import RSSConfig, TelegramConfig
    from src.main import build_sources
    from src.sources.smartrecruiters import SmartRecruitersSource

    config = Config(
        telegram=TelegramConfig(token="t", chat_id="1"),
        search=search,
        llm=LLMConfig(scoring_model="m", application_model="m"),
        finance=None,
        rss=RSSConfig(enabled=False, feeds=[]),
        companies=[CompanyRef(ats="smartrecruiters", board="Believe",
                              theme="music")],
    )

    source = build_sources(config)[0]
    assert isinstance(source, SmartRecruitersSource)
    assert source._title_filter("Data Engineer") is True
    assert source._title_filter("Account Manager") is False


def test_in_scope_title_matches_a_padded_signal(search):
    from src.main import in_scope_title

    search.data_signals = ["data", " ml"]
    matches = in_scope_title(search)
    assert matches("ML Engineer") is True
    assert matches("HTML Developer") is False


async def test_a_reconsidered_posting_is_scored_under_the_new_rules(db, search,
                                                                    finance):
    """The end-to-end guarantee: forgotten, the job goes through the day's
    filters again and reaches the model, instead of staying frozen on the old
    verdict."""
    job = make_job(title="ML Engineer")
    db.save(job, filter_reason="title:out_of_scope")

    llm = StubLLM(high_score())
    search.data_signals = ["data", " ml"]

    # Without re-examination, exists() short-circuits the filter: nothing
    # reaches the model.
    await run_collect_cycle([StubSource("s", [make_job(title="ML Engineer")])],
                            db, StubNotifier(), llm, search, finance, {},
                            paused=False)
    assert llm.calls == []

    db.forget_rule_rejections()
    await run_collect_cycle([StubSource("s", [make_job(title="ML Engineer")])],
                            db, StubNotifier(), llm, search, finance, {},
                            paused=False)

    assert llm.calls == [job.id]
    assert db.get_filter_reason(job.id) is None


async def test_the_same_opening_on_another_board_next_cycle_is_kept_once(
        db, search, finance):
    """Audit bug 11: read on one board, then on another six hours later, the
    same opening was scored and shown twice. The stored fingerprint finds
    the twin across cycles."""
    notifier, llm = StubNotifier(), StubLLM(high_score())
    first = make_job(source="wttj", url="https://wttj/1")
    await run_collect_cycle([StubSource("wttj", [first])], db, notifier, llm,
                            search, finance, {}, paused=False)

    again = make_job(source="jobspy", url="https://linkedin/9")
    await run_collect_cycle([StubSource("jobspy", [again])], db, notifier, llm,
                            search, finance, {}, paused=False)

    assert llm.calls == [first.id]
    assert len(notifier.alerts) == 1
    assert db.get_filter_reason(again.id) == f"duplicate:{first.id}"


async def test_a_twin_set_aside_for_a_retryable_reason_does_not_block(
        db, search, finance):
    """Only a retained offer is a twin: one that failed at the model must not
    stop the same opening from passing elsewhere."""
    failed = make_job(source="wttj", url="https://wttj/1")
    db.save(failed, filter_reason="llm_failed")
    notifier, llm = StubNotifier(), StubLLM(high_score())

    other = make_job(source="jobspy", url="https://linkedin/9")
    await run_collect_cycle([StubSource("jobspy", [other])], db, notifier, llm,
                            search, finance, {}, paused=False)

    assert llm.calls == [other.id]


class HangingSource(BaseSource):
    name = "hangs"
    fetch_timeout = 0.05

    async def fetch(self):
        import asyncio
        await asyncio.sleep(10)
        return []


async def test_a_hanging_source_is_abandoned_and_the_cycle_goes_on(
        db, search, finance):
    """Audit bug 13: no timeout per source, one that hung held the cycle."""
    notifier, llm = StubNotifier(), StubLLM(high_score())
    health = {}

    await run_collect_cycle([HangingSource(), StubSource("s", [make_job()])],
                            db, notifier, llm, search, finance, health,
                            paused=False)

    assert health["hangs"]["ok"] is False
    assert "timeout" in health["hangs"]["error"]
    assert len(llm.calls) == 1


async def test_an_error_without_message_is_logged_by_its_type(db, search, finance):
    notifier, llm = StubNotifier(), StubLLM(high_score())
    health = {}

    await run_collect_cycle([StubSource("mute", error=RuntimeError())], db,
                            notifier, llm, search, finance, health, paused=False)

    assert health["mute"]["error"] == "RuntimeError()"


class CountingSource(StubSource):
    reads = 0

    async def fetch(self):
        CountingSource.reads += 1
        return await super().fetch()


async def test_a_quiet_board_is_read_less_often(db, search, finance):
    """Four reads without anything new: the board waits twelve hours. A
    new offer puts it back on every cycle."""
    from src.source_rhythm import SourceRhythm
    notifier, llm = StubNotifier(), StubLLM(low_score())
    CountingSource.reads = 0
    for _ in range(6):
        await run_collect_cycle([CountingSource("quiet", [])], db, notifier,
                                llm, search, finance, {}, paused=False)

    assert CountingSource.reads == 4
    assert SourceRhythm(db).interval("quiet") is not None


def test_config_names_give_the_employer_its_display_name(search):
    """Audit: Ashby and Lever capitalise the slug, which showed "Mistral.ai"."""
    from src.config import CompanyRef, Config, LLMConfig
    from src.config import RSSConfig, TelegramConfig
    from src.main import build_sources

    config = Config(
        telegram=TelegramConfig(token="t", chat_id="1"),
        search=search,
        llm=LLMConfig(scoring_model="m", application_model="m"),
        finance=None,
        rss=RSSConfig(enabled=False, feeds=[]),
        companies=[CompanyRef(ats="ashby", board="mistral.ai", theme="ai",
                              names=["Mistral AI"]),
                   CompanyRef(ats="ashby", board="qonto", theme="fintech")],
    )

    named, plain = build_sources(config)
    assert named.display_name == "Mistral AI"
    assert getattr(plain, "display_name", None) is None


async def test_the_display_name_reaches_the_stored_offer(db, search, finance):
    job = make_job(company="Mistral.ai")
    source = StubSource("ashby:mistral.ai", [job])
    source.display_name = "Mistral AI"

    await run_collect_cycle([source], db, StubNotifier(), StubLLM(high_score()),
                            search, finance, {}, paused=False)

    with db._conn() as conn:
        stored = conn.execute("SELECT company FROM jobs WHERE id = ?",
                              (job.id,)).fetchone()
    assert stored["company"] == "Mistral AI"
