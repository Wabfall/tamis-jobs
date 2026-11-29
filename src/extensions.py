"""Extensions: code kept outside this repository that plugs in at start.

The open-source core runs alone. A private package (sources that may not be
published, paid features of a hosted instance) adds itself through one
function, `register(registry)`, found in either of two ways:

- an installed package declaring an entry point in the group
  `job_hunter.extensions` (``[project.entry-points."job_hunter.extensions"]``);
- a module named in the environment variable `JOB_HUNTER_EXTENSIONS`
  (comma-separated import paths), for an image that copies a package next to
  `src/` without installing it.

What an extension may add is what the registry offers, nothing else: ATS
families, sources built from the configuration, web routes, and feature
names the pages read from `/board/api/me` to show what the instance has.

An extension that fails to load is logged at ERROR and skipped: the core keeps
collecting. Its sources then go missing, which the admin page's source
monitoring shows.
"""
from __future__ import annotations

import importlib
import logging
import os
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from aiohttp import web

    from src.config import CompanyRef, Config
    from src.sources.base import BaseSource

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "job_hunter.extensions"
ENV_VAR = "JOB_HUNTER_EXTENSIONS"

# Builds one board from its `companies:` entry; the second argument is the
# cheap title test (`main.in_scope_title`) some boards rank with.
AtsBuilder = Callable[["CompanyRef", Callable[[str], bool]], "BaseSource"]
SourceFactory = Callable[["Config"], list["BaseSource"]]
RouteAdder = Callable[["web.Application"], None]
# Builds a query planner (`search_plan.Planner`) from the configuration, or
# with its defaults when given None.
PlannerFactory = Callable[["Config | None"], object]
# (board name, switched on in config.yml) for the admin's source monitoring.
BoardDeclarer = Callable[["Config"], list[tuple[str, bool]]]


@dataclass
class Registry:
    ats: dict[str, AtsBuilder] = field(default_factory=dict)
    source_factories: list[SourceFactory] = field(default_factory=list)
    route_adders: list[RouteAdder] = field(default_factory=list)
    features: set[str] = field(default_factory=set)
    planner_factories: list[PlannerFactory] = field(default_factory=list)
    board_declarers: list[BoardDeclarer] = field(default_factory=list)
    board_labels: dict[str, str] = field(default_factory=dict)
    board_families: set[str] = field(default_factory=set)
    # Families read by one source for several sites (`jobspy` reads
    # `jobspy:linkedin` and `jobspy:indeed`): the monitor maps a site to it.
    multi_site_families: set[str] = field(default_factory=set)
    # Named objects the core calls when present (`applications.pack()`), so
    # that a feature can live outside the repository behind a stable name.
    services: dict[str, object] = field(default_factory=dict)
    loaded: list[str] = field(default_factory=list)
    # Names the core already serves, which an extension may not take over:
    # shadowing `greenhouse` would change what every instance collects
    # without a line of the core saying so.
    reserved_ats: frozenset[str] = frozenset()

    def add_ats(self, name: str, builder: AtsBuilder) -> None:
        key = name.strip().lower()
        if key in self.reserved_ats or key in self.ats:
            raise ValueError(f"ats {key!r} is already registered")
        self.ats[key] = builder

    def add_sources(self, factory: SourceFactory) -> None:
        self.source_factories.append(factory)

    def add_routes(self, adder: RouteAdder) -> None:
        self.route_adders.append(adder)

    def add_planner(self, factory: PlannerFactory) -> None:
        self.planner_factories.append(factory)

    def add_boards(self, declare: BoardDeclarer, *, labels: dict[str, str] | None = None,
                   families=(), multi_site=()) -> None:
        """Job boards for the source monitoring: what config.yml declares,
        their readable names, and the name families that are boards rather
        than one employer's careers page."""
        self.board_declarers.append(declare)
        self.board_labels.update(labels or {})
        self.board_families.update(families)
        self.multi_site_families.update(multi_site)

    def provide(self, name: str, service: object) -> None:
        if name in self.services:
            raise ValueError(f"service {name!r} is already provided")
        self.services[name] = service

    def service(self, name: str):
        return self.services.get(name)

    def add_feature(self, name: str) -> None:
        self.features.add(name.strip())

    def has(self, feature: str) -> bool:
        return feature in self.features


def _env_modules() -> list[str]:
    return [name.strip() for name in os.getenv(ENV_VAR, "").split(",") if name.strip()]


def _candidates() -> list[tuple[str, Callable[[], Callable[[Registry], None]]]]:
    found = []
    for point in entry_points(group=ENTRY_POINT_GROUP):
        found.append((point.name, point.load))
    for module in _env_modules():
        found.append((module, _module_register(module)))
    return found


def _module_register(module: str) -> Callable[[], Callable[[Registry], None]]:
    def resolve() -> Callable[[Registry], None]:
        return importlib.import_module(module).register
    return resolve


def load(reserved_ats=()) -> Registry:
    """Runs every extension's `register` once and returns what they added."""
    registry = Registry(reserved_ats=frozenset(name.lower() for name in reserved_ats))
    for name, resolve in _candidates():
        try:
            resolve()(registry)
        except Exception:
            logger.exception("extension %s failed to load, skipped", name)
            continue
        registry.loaded.append(name)
        logger.info("extension %s loaded", name)
    return registry


def ensure(registry: Registry, required) -> None:
    """Stops the start when an extension the configuration requires did not
    load: missing, it would take its sources away without a word."""
    missing = [name for name in required if name not in registry.loaded]
    if missing:
        raise RuntimeError(
            f"required extension(s) not loaded: {missing} — check "
            f"{ENV_VAR} and PYTHONPATH (loaded: {registry.loaded or 'none'})"
        )


_current: Registry | None = None


def current(reserved_ats=()) -> Registry:
    """The registry of this process, loaded on first use."""
    global _current
    if _current is None:
        _current = load(reserved_ats)
    return _current


def reset(registry: Registry | None = None) -> None:
    """Tests: forget the loaded registry, or put one in its place."""
    global _current
    _current = registry
