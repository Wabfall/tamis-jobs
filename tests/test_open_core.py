"""Open core: every source says how it reaches its offers, an instance chooses
which tiers run, and code kept outside the repository plugs in through
`src.extensions`."""
import importlib
import inspect
import os
import pkgutil
import sys
import types

import pytest

import src.sources
from src import extensions
from src.config import _allowed_tiers, load_config
from src.sources.base import ACCESS_TIERS, HOSTED_TIERS, OFFICIAL, SCRAPING, BaseSource
from tests.conftest import EXAMPLE_CONFIG


def _source_classes():
    for module_info in pkgutil.iter_modules(src.sources.__path__):
        module = importlib.import_module(f"src.sources.{module_info.name}")
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if (issubclass(cls, BaseSource) and cls is not BaseSource
                    and cls.__module__ == module.__name__ and not inspect.isabstract(cls)):
                yield cls


def _config(monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", os.environ.get("TELEGRAM_TOKEN", "x"))
    monkeypatch.setenv("TELEGRAM_CHAT_ID", os.environ.get("TELEGRAM_CHAT_ID", "1"))
    return load_config(EXAMPLE_CONFIG)


def test_every_source_declares_its_access_tier():
    classes = list(_source_classes())
    assert len(classes) >= 18
    for cls in classes:
        assert cls.access_tier in ACCESS_TIERS, cls.__name__


def test_the_core_holds_no_scraping_source():
    """The scraping sources live in perso/job_hunter_perso, outside the core
    that gets published."""
    assert not [cls.__name__ for cls in _source_classes() if cls.access_tier == SCRAPING]


def test_a_required_extension_that_did_not_load_stops_the_start():
    registry = extensions.Registry(loaded=["other"])
    extensions.ensure(registry, ())
    extensions.ensure(registry, ("other",))
    with pytest.raises(RuntimeError, match="job_hunter_perso"):
        extensions.ensure(registry, ("job_hunter_perso",))




def test_a_hosted_service_runs_official_sources_only():
    assert HOSTED_TIERS == (OFFICIAL,)


def test_allowed_tiers_default_to_all_and_refuse_a_typo():
    assert _allowed_tiers(None) == ACCESS_TIERS
    assert _allowed_tiers("official") == ("official",)
    with pytest.raises(ValueError, match="unknown tier"):
        _allowed_tiers(["oficial"])
    with pytest.raises(ValueError, match="empty"):
        _allowed_tiers([])




def test_the_hosted_profile_builds_official_sources_only(monkeypatch):
    import dataclasses

    from src.main import build_sources

    config = dataclasses.replace(_config(monkeypatch), allowed_tiers=HOSTED_TIERS)
    sources = build_sources(config)
    assert sources
    assert {source.access_tier for source in sources} == {OFFICIAL}


class _PrivateSource(BaseSource):
    access_tier = SCRAPING
    name = "private"

    def __init__(self, board="", theme="data"):
        self.board, self.theme = board, theme

    async def fetch(self):
        return []


def test_an_extension_adds_an_ats_and_sources(monkeypatch):
    import dataclasses

    from src.config import CompanyRef
    from src.main import build_sources

    registry = extensions.Registry()
    registry.add_ats("privateats", lambda company, title_filter: _PrivateSource(company.board))
    registry.add_sources(lambda config: [_PrivateSource("extra")])
    extensions.reset(registry)

    base = _config(monkeypatch)
    company = CompanyRef(ats="privateats", board="acme", theme="data", tier="A")
    config = dataclasses.replace(base, companies=[company])
    boards = [getattr(source, "board", None) for source in build_sources(config)]
    assert "acme" in boards and "extra" in boards

    hosted = dataclasses.replace(config, allowed_tiers=HOSTED_TIERS)
    assert not [s for s in build_sources(hosted) if isinstance(s, _PrivateSource)]


def test_an_extension_cannot_take_over_a_core_ats():
    registry = extensions.Registry(reserved_ats=frozenset({"greenhouse"}))
    with pytest.raises(ValueError):
        registry.add_ats("Greenhouse", lambda company, title_filter: None)


def test_extensions_load_from_the_environment_and_a_broken_one_is_skipped(monkeypatch, caplog):
    good = types.ModuleType("jh_test_good_ext")
    good.register = lambda registry: registry.add_feature("application_pack")
    broken = types.ModuleType("jh_test_broken_ext")

    def _fail(registry):
        raise RuntimeError("boom")
    broken.register = _fail
    monkeypatch.setitem(sys.modules, "jh_test_good_ext", good)
    monkeypatch.setitem(sys.modules, "jh_test_broken_ext", broken)
    monkeypatch.setenv(extensions.ENV_VAR, "jh_test_broken_ext, jh_test_good_ext")

    registry = extensions.load()
    assert registry.has("application_pack")
    assert registry.loaded == ["jh_test_good_ext"]
    assert "jh_test_broken_ext failed to load" in caplog.text


def test_pro_elements_stay_hidden_until_the_instance_lists_their_feature():
    from pathlib import Path

    static = Path("src/desk/static")
    css = (static / "design-system.css").read_text(encoding="utf-8")
    assert "[data-feature]:not([data-feature-on]) { display: none !important; }" in css
    shell = (static / "shell.js").read_text(encoding="utf-8")
    assert 'setAttribute("data-feature-on"' in shell


def test_a_source_without_a_tier_is_reported(caplog):
    from src.main import allowed_sources

    class _Untiered(_PrivateSource):
        access_tier = ""
        name = "untiered"

    assert allowed_sources([_Untiered()], ACCESS_TIERS) == []
    assert "untiered declares no access_tier" in caplog.text




def test_the_income_line_names_the_configured_city():
    from src import notifier
    from tests.conftest import make_job

    job = make_job()
    job.net_delta_eur = 120
    notifier.set_baseline_city("barcelona")
    assert "vs Barcelona" in notifier._delta_line(job, "en")
    notifier.set_baseline_city(None)
    assert "your reference city" in notifier._delta_line(job, "en")
    notifier.set_baseline_city("barcelona")
