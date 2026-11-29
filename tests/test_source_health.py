"""A source outage is announced once, and a dead board is looked for elsewhere."""

from datetime import datetime, timedelta, timezone

import pytest

from src import main as main_module
from src.board_discovery import Alternative, find_alternatives, slug_variants
from src.database import Database
from src.notifier import format_source_event
from src.source_health import (DEAD, DEAD_AFTER, FAILING, FAILING_AFTER,
                               RECOVERED, SourceHealth, is_gone)
from tests.test_cycle import StubLLM, StubNotifier, StubSource, high_score

NOW = datetime(2026, 9, 15, 12, tzinfo=timezone.utc)
GONE = "greenhouse board 'nativeinstruments': HTTP 404 for https://x"


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "t.db"))


def test_a_404_is_a_board_gone_but_a_timeout_is_not():
    assert is_gone("greenhouse:x", GONE)
    assert is_gone("lever:x", "HTTP 410 for https://x")
    assert not is_gone("wttj", "HTTP 503 for https://x")
    assert not is_gone("ashby:x", "timeout")


def test_workday_says_gone_with_a_422():
    assert is_gone("workday:ag", "HTTP 422 for https://x")
    assert not is_gone("ashby:x", "HTTP 422 for https://x")


def test_a_dead_board_is_announced_once_at_the_threshold(db):
    health = SourceHealth(db)
    events = [health.failure("greenhouse:ni", GONE, NOW) for _ in range(10)]
    assert events.count(DEAD) == 1
    assert events.index(DEAD) == DEAD_AFTER - 1


def test_an_ordinary_failure_waits_longer_before_speaking(db):
    health = SourceHealth(db)
    events = [health.failure("wttj", "HTTP 503", NOW) for _ in range(20)]
    assert events.count(FAILING) == 1
    assert events.index(FAILING) == FAILING_AFTER - 1
    assert DEAD not in events


def test_recovery_is_announced_only_after_a_announced_failure(db):
    health = SourceHealth(db)
    health.failure("wttj", "HTTP 503", NOW)
    assert health.success("wttj") is None

    for _ in range(FAILING_AFTER):
        health.failure("wttj", "HTTP 503", NOW)
    assert health.success("wttj") == RECOVERED
    assert health.success("wttj") is None


def test_the_counters_survive_a_restart(db):
    """_HEALTH lives in memory: a redeployment re-notified every outage."""
    first = SourceHealth(db)
    for _ in range(DEAD_AFTER):
        first.failure("greenhouse:ni", GONE, NOW)
    first.save()

    second = SourceHealth(db)
    assert second.is_dead("greenhouse:ni")
    assert second.failure("greenhouse:ni", GONE, NOW) is None


def test_a_dead_board_is_probed_once_a_day(db):
    health = SourceHealth(db)
    for _ in range(DEAD_AFTER):
        health.failure("greenhouse:ni", GONE, NOW)

    assert not health.should_fetch("greenhouse:ni", NOW + timedelta(hours=6))
    assert health.should_fetch("greenhouse:ni", NOW + timedelta(hours=24))
    assert health.should_fetch("ashby:other", NOW)


def test_slug_variants_use_the_known_company_names():
    variants = slug_variants("nativeinstruments", ["Native Instruments"])
    assert variants[0] == "nativeinstruments"
    assert "native-instruments" in variants
    assert "NativeInstruments" in variants


async def test_alternatives_skip_the_dead_board_and_count_postings():
    asked = []

    async def fetch(url):
        asked.append(url)
        if "ashbyhq.com" in url and url.endswith("/native-instruments"):
            return {"jobs": [{}, {}]}
        if "smartrecruiters" in url:
            return {"totalFound": 0}  # 200 for an unknown company
        return None

    found = await find_alternatives("greenhouse:nativeinstruments",
                                    ["Native Instruments"], fetch=fetch)

    assert found == [Alternative("ashby", "native-instruments", 2)]
    assert "https://boards-api.greenhouse.io/v1/boards/nativeinstruments/jobs" \
        not in asked


def test_the_dead_message_gives_the_replacement_line():
    text = format_source_event(DEAD, "greenhouse:ni", GONE,
                               [Alternative("ashby", "native-instruments", 2)])
    assert "{ats: ashby, board: native-instruments}" in text


def test_the_dead_message_says_when_nothing_was_found():
    assert "retire la ligne" in format_source_event(DEAD, "greenhouse:ni", GONE, [])


async def test_a_dead_board_sends_one_message_over_many_cycles(db, monkeypatch):
    async def no_alternative(name, names, fetch=None):
        return []

    monkeypatch.setattr(main_module, "find_alternatives", no_alternative)
    notifier = StubNotifier()
    source = StubSource("greenhouse:ni", error=RuntimeError(GONE))
    search, finance = _cycle_config()

    for _ in range(12):
        await main_module.run_collect_cycle([source], db, notifier,
                                            StubLLM(high_score()), search,
                                            finance, {}, paused=False)

    assert [event for event, *_ in notifier.events] == [DEAD]


def _cycle_config():
    from src.config import CityCost, FinanceConfig, SearchConfig
    search = SearchConfig(
        alert_threshold=80, digest_threshold=55, digest_size=5, max_age_days=45,
        countries=["FR"], weights={"growth": 50, "stack": 50},
        data_signals=["data"], role_signals=["engineer"], titles_exclude=[],
        company_blacklist=[],
    )
    finance = FinanceConfig(
        current_net_monthly=2400, baseline_city="barcelona",
        cities={"barcelona": CityCost(rent=1150, living=700, tax_rate=0.22)},
    )
    return search, finance
