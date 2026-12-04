"""The expectations form, and its translation into the scorer's scales.

Two objects, two audiences. `UserPreferences` is what the user declares:
wanted job families, zones, weights. It validates itself, is stored as JSON
and fills the `/board/preferences` page. `ScoringPrefs` is what the scorer
reads: the same scales as `config.yml`, in the exact shape `_assemble`
already consumes. Going from one to the other (`to_scoring`) is the only
place where the form becomes a score.

As long as `search.multi_user_scoring` is false, nothing here rates an
offer: batch 4 plugs `ScoringPrefs` into stages 2 and 3.

Validation messages are `lazy` texts: they read as English in logs and
tests, and the web layer translates them for the reader.
"""
import copy
import json
import logging
import re
from dataclasses import asdict, dataclass, field
from dataclasses import replace as dataclasses_replace
from datetime import datetime, timezone
from types import SimpleNamespace

import yaml

from src import places, taxonomy
from src.config import Config, PreferenceConfig, SearchConfig
from src.i18n import lazy
from src.llm import ROLE_FAMILIES, ScoreResult
from src.preferences import REGION_PLACES, region_of
from src.scorer import weighted_score
from src.users import OWNER_USER_ID, UserRepository

logger = logging.getLogger(__name__)

# The offer-side contract vocabulary, that of `Job.contract`. The form says
# "cdi" and "freelance"; batch 4's hard filter compares with the offer, so
# `ScoringPrefs` speaks like it.
JOB_CONTRACTS = {"cdi": "permanent", "freelance": "contractor"}

# The accepted working languages. None is filtered per user today:
# `filters._language_block_reason` sets aside upstream, for everyone, the
# offers that require a language other than French or English.
DEFAULT_LANGUAGES = ("fr", "en")

# What the current scoring prompt (`prompts.SCORING_SYSTEM`, stack axis) says
# of account no. 1: "what he masters and wants to deepen - Python, SQL, dbt,
# orchestration, warehouses (BigQuery and equivalents), streaming, data
# quality and data contracts". That is the wanted stack; the known stack
# comes from `competences` in profile.yaml. The values are stored tokens:
# they stay as they were first written.
PROMPT_STACK = ("python", "sql", "dbt", "orchestration", "bigquery",
                "streaming", "qualité des données", "contrats de données")

# The passion axis of the same prompt, `search.passion_axis.sectors`:
# importance 5 out of 5 each, the whole axis with no ranking between them.
PROMPT_PASSION_WEIGHT = 5


def prompt_passion(cfg: Config) -> dict[str, int]:
    return {code: PROMPT_PASSION_WEIGHT for code in cfg.search.passion_sectors}


def _fold_words(items) -> list[str]:
    """Trimmed, lowercased, deduplicated, in order.

    The same normalisation as `_words` in the form: without it, the batch's
    invariant would compare "Python" with "python".
    """
    out = []
    for item in items:
        word = str(item).strip().lower()
        if word and word not in out:
            out.append(word)
    return out


def candidate_facts(cfg: Config, profile_text: str) -> dict:
    """The facts about the candidate that `ScoringPrefs` carries besides the
    scales.

    A single source for `ScoringPrefs.from_config` and for the `from_config`
    prefill: that is what keeps the invariant. The profile is read on a
    best-effort basis: a free text provides neither stack nor years, and
    breaks nothing.
    """
    try:
        data = yaml.safe_load(profile_text or "")
    except yaml.YAMLError:
        data = None
    if not isinstance(data, dict):
        data = {}

    years = (data.get("situation") or {}).get("annees_experience")
    if isinstance(years, bool) or not isinstance(years, int) \
            or not 0 <= years <= 50:
        years = 0           # 0 = unknown; the contract wants an integer

    known = []
    skills = data.get("competences") or {}
    if isinstance(skills, dict):
        for group in skills.values():
            known.extend(group or [])

    # Folded onto the closed sector vocabulary: a passion that annotation
    # never produces could not bring anything closer.
    passion = {}
    for interest in data.get("centres_interet") or []:
        sector = sector_of(interest)
        if sector:
            passion[sector] = 5
    passion.update(prompt_passion(cfg))

    return {
        "stack_known": _fold_words(known),
        "stack_wanted": list(PROMPT_STACK),
        "passion_sectors": passion,
        "years_experience": years,
        # No salary floor is declared today: the money axis compares with
        # the current net pay (`finance.current_net_monthly`).
        "min_salary_cdi": None,
        # No `search.refine_threshold` yet: the digest threshold stands in
        # for it, since refining an offer that would not get in is useless.
        # The `getattr` lets batch 4 add the setting to the config.
        "refine_threshold": getattr(cfg.search, "refine_threshold",
                                    cfg.search.digest_threshold),
        # Amendment no. 2, point 14: three fields of `FinanceConfig` are
        # personal, and only three. The city table, the exchange rates and
        # the freelance parameters stay shared: they are market facts. Batch
        # 4 derives a `FinanceConfig` per user from them
        # (`personal_finance`); here they are only carried.
        "current_net_monthly": cfg.finance.current_net_monthly,
        "baseline_city": cfg.finance.baseline_city,
        "remote_residence_city": cfg.finance.remote_residence_city,
    }


def sector_of(name) -> str | None:
    """Maps "Jeu vidéo" to "jeu_video" if it is a known sector, else None."""
    code = "_".join(taxonomy.fold(name).replace("-", " ").split())
    return code if code in taxonomy.SECTORS else None


# The terms `config.yml` sent to the sources until 2026-10-09 (batch 5 of
# open expectations), JobSpy first then the national sources. Collection now
# draws them from each account's jobs (`search_plan.search_terms`): they only
# serve to build those of account no. 1, on first start as on the migration
# of its document. They are search terms, sent as written.
OWNER_SEARCH_TERMS = (
    "data engineer", "analytics engineer", "data platform", "ingenieur data",
    "architecte data", "machine learning engineer", "mlops", "big data",
    "lead data", "ai engineer", "data scientist", "databricks", "snowflake",
)


# The classes of `preferences.region_of`, as places of the gazetteer: those
# `preferences.place_region` reads back for Paris and western France.
LEGACY_ZONES = REGION_PLACES


def zones_from_legacy(region_bonus, city_bonus, excluded_zones=()) -> dict:
    """The location scales of schema 2 (and of `config.yml`), as zones.

    Lossless, thanks to the rule "the most precise zone decides": France
    carries the province bonus, the western regions and Île-de-France their
    own, and each city with a bonus becomes a zone carrying its bonus PLUS
    that of its class — Angers, 4 city points in western France at 18,
    becomes a zone at 22. A city's class is read by `preferences.region_of`,
    the adapter kept for this translation.

    An excluded class gives excluded zones; "remote" is not a place and
    becomes `remote` ("refused" if excluded, "preferred" if it had a bonus).
    Returns the four location fields of schema 3.
    """
    rb = dict(region_bonus or {})
    excluded = set(excluded_zones or ())
    zones: dict[str, dict] = {}

    def add(place: str, bonus: int, is_excluded: bool) -> None:
        zones[place] = {"place": place, "radius_km": 0,
                        "bonus": min(MAX_POINTS, bonus), "excluded": is_excluded}

    # Without a "France" zone, a regional zone at zero would say nothing: it
    # is only set if it carries a bonus or an exclusion. With it, they must
    # all be set, so that France does not cover them.
    france = bool(rb.get("province")) or "province" in excluded
    for klass in ("grand_ouest", "idf", "province"):
        if france or rb.get(klass) or klass in excluded:
            for place in LEGACY_ZONES[klass]:
                add(place, rb.get(klass, 0), klass in excluded)
    for name, points in (city_bonus or {}).items():
        place = places.locate(name)
        klass = region_of(SimpleNamespace(location=name))
        if place is None or place.kind == "country" or klass == "remote":
            logger.warning("zones: city %r missing from the gazetteer, bonus "
                           "of %s points dropped", name, points)
            continue
        add(place.id, points + rb.get(klass, 0), klass in excluded)

    if "remote" in excluded:
        remote = "refused"
    elif rb.get("remote"):
        remote = "preferred"
    else:
        remote = "accepted"
    return {"zones": list(zones.values()), "zones_only": False,
            "remote": remote, "remote_bonus": rb.get("remote", 0)}


def owner_zones(cfg: Config) -> dict:
    """The zones of account no. 1, translated from `config.yml`."""
    prefs = cfg.search.preferences
    return zones_from_legacy(prefs.region_bonus, prefs.city_bonus)


def owner_search_facts(cfg: Config) -> dict:
    """The search criteria of account no. 1, as `config.yml` holds them.

    A single source for `ScoringPrefs.from_config`, `from_config` and the
    migration of its stored document: that is what keeps the invariant. Its
    search terms become catalogue jobs, and those not in it ("databricks",
    "big data") custom jobs.
    """
    jobs, custom = taxonomy.jobs_for_terms(OWNER_SEARCH_TERMS)
    return {
        # In catalogue order, the one validation returns.
        "jobs": [j for j in JOB_IDS if j in jobs],
        "custom_jobs": custom,
        "title_exclude": _fold_words(cfg.search.titles_exclude),
        "countries": [c for c in cfg.search.countries if c in taxonomy.COUNTRIES],
        "companies_blocked": _fold_words(cfg.search.company_blacklist),
    }


@dataclass
class ScoringPrefs:
    """Everything the scorer and the notifications read for a user.

    The first five fields and `preferences` are the arguments `rescore` and
    `apply_score` already take, under the same names as in `SearchConfig`:
    a `ScoringPrefs` is passed where `cfg.search` used to be.
    `preferences` is a `PreferenceConfig`, not a copy of its shape, so that
    `_assemble` has nothing to learn.

    Then come the notification thresholds, then stage 2's hard filters,
    which do not exist in the scorer yet, the free profile for stage 3's
    prompt, and finally the facts about the candidate from which stage 2
    approximates growth, stack and passion (amendment, point 9).
    """
    weights: dict[str, int]
    seniority_penalty: dict[str, int]
    mission_terms: dict[str, int]
    work_mode_penalty: dict[str, int]
    tier_bonus: dict[str, int]
    preferences: PreferenceConfig
    alert_threshold: int
    digest_threshold: int
    digest_size: int
    # Least privilege (see `nothing_wanted`): set, this account wants no
    # offer at all, and `hard_filter` says why. A hand-built ScoringPrefs
    # leaves it None and keeps "empty = no constraint".
    wants_nothing: str | None = None
    # "absolute": the two thresholds above, in points. "relative": a rank in
    # this account's own scores (see `src/thresholds.py`), the points then
    # only serve while there are too few scores to rank. A hand-built
    # ScoringPrefs keeps the historical behaviour.
    threshold_mode: str = "absolute"
    excluded_role_families: list[str] = field(default_factory=list)
    contracts: list[str] = field(
        default_factory=lambda: list(JOB_CONTRACTS.values()))
    # No IT consultancy for a permanent job, yes as a freelancer: the rule
    # of `filters.py`.
    esn_ok_cdi: bool = False
    esn_ok_freelance: bool = True
    # Schema 3: outside the zones, the offer is set aside; and the fate of an
    # offer naming no place. The zones themselves are in
    # `preferences.zones`, with their bonuses: a single source for the score
    # and for the filter.
    zones_only: bool = False
    remote: str = "accepted"
    remote_countries: list[str] = field(default_factory=list)
    languages: list[str] = field(
        default_factory=lambda: list(DEFAULT_LANGUAGES))
    profile_text: str = ""
    profile_details: dict = field(default_factory=dict)
    stack_known: list[str] = field(default_factory=list)
    stack_wanted: list[str] = field(default_factory=list)
    stack_known_levels: dict[str, str] = field(default_factory=dict)
    stack_wanted_levels: dict[str, str] = field(default_factory=dict)
    # Sector -> importance from 0 to 5.
    passion_sectors: dict[str, int] = field(default_factory=dict)
    years_experience: int = 0
    min_salary_cdi: int | None = None
    # Pre-score above which stage 3 refines the offer, budget permitting.
    refine_threshold: int = 55
    # The financial situation, personal since amendment no. 2: the current
    # net pay, the city whose disposable income serves as reference, and the
    # future city chosen for full remote (None = unknown).
    current_net_monthly: int = 0
    baseline_city: str = ""
    remote_residence_city: str | None = None
    # Where the reader lives (a place id) and the longest commute they accept,
    # one way: the commute axis replaces the housing one once a home is set.
    home_place: str | None = None
    commute_max_minutes: int = 45
    # Schema v2 (2026-10-09). Jobs and excluded words serve collection and
    # the pre-LLM gate (batches 4 and 5); countries, excluded words and
    # blocked companies already play in `hard_filter`. Empty = no constraint:
    # a hand-built `ScoringPrefs` filters nothing it did not ask for.
    jobs: list[str] = field(default_factory=list)
    custom_jobs: list[dict] = field(default_factory=list)
    title_exclude: list[str] = field(default_factory=list)
    levels: list[str] = field(default_factory=list)
    excluded_levels: list[str] = field(default_factory=list)
    countries: list[str] = field(default_factory=list)
    companies_liked: dict[str, int] = field(default_factory=dict)
    companies_blocked: list[str] = field(default_factory=list)

    @classmethod
    def from_config(cls, cfg: Config, profile_text: str = "") -> "ScoringPrefs":
        """The scales of `config.yml`, as the scorer reads them today.

        This is the reference of the batch's invariant: account no. 1
        prefilled, passed through `to_scoring`, must give exactly this
        object. `profile_text` is optional because the config carries none;
        the invariant passes it to compare the whole object. The facts about
        the candidate come from `candidate_facts`, the source the prefill
        shares.

        Copies, never views: see `test_scoring_prefs_are_a_copy_not_a_view`.
        """
        s = cfg.search
        location = owner_zones(cfg)
        facts = candidate_facts(cfg, profile_text)
        return cls(
            weights=dict(s.weights),
            seniority_penalty=dict(s.seniority_penalty),
            mission_terms=dict(s.mission_terms),
            work_mode_penalty=dict(s.work_mode_penalty),
            tier_bonus=dict(s.tier_bonus),
            # Family scale completed by the taxonomy: a config built without
            # `load_config` is not completed yet. Region and cities become
            # zones (`zones_from_legacy`), as in account no. 1's document.
            preferences=dataclasses_replace(
                copy.deepcopy(s.preferences),
                role_penalty=taxonomy.expand_role_penalty(
                    s.preferences.role_penalty),
                region_bonus={}, city_bonus={},
                level_penalty=DEFAULT_LEVEL_PENALTY,
                years_experience=facts["years_experience"],
                zones=location["zones"],
                remote_bonus=_remote_bonus(location["remote"],
                                           location["remote_bonus"])),
            zones_only=location["zones_only"],
            remote=location["remote"],
            alert_threshold=s.alert_threshold,
            digest_threshold=s.digest_threshold,
            digest_size=s.digest_size,
            profile_text=profile_text,
            **facts,
            **owner_search_facts(cfg),
        )


# --- the form ----------------------------------------------------------------

# The closed vocabularies. Each is the one the scorer already knows: an
# unknown key would be accepted by the dictionary and ignored by the scorer,
# hence a setting that does nothing without saying so.
# The classes of `preferences.region_of`: the location vocabulary of schema
# 2, read only to migrate it.
REGIONS = ("grand_ouest", "province", "idf", "remote")
REMOTE_MODES = ("accepted", "preferred", "refused")
TIERS = ("S", "A", "B", "C")
CONTRACTS = tuple(JOB_CONTRACTS)
WEIGHT_AXES = ("growth", "stack", "passion", "money", "housing")
SENIORITY_FITS = ("under", "match", "over")
WORK_MODES = ("onsite", "hybrid", "remote")
# The two steps of `preferences.years_points`, whose thresholds (7 and 9
# years) are in the code: the form sets the points, not the steps.
YEARS_STEPS = ("at_least_7", "at_least_9")
TITLE_KINDS = ("senior",)
ONSITE_DAYS = (0, 1, 2, 3, 4, 5)
LEVELS = tuple(taxonomy.LEVELS)
COUNTRIES = tuple(taxonomy.COUNTRIES)
JOB_IDS = tuple(taxonomy.JOBS)

# The version of the stored document. 1: batch 3's form (2026-09-21).
# 2: jobs, countries, levels, companies (2026-10-09). 3: zones, instead of
# the region and city bonuses (2026-10-09). 4: internship and
# apprenticeship, lead and staff as separate levels (2026-12-04). An older
# document is migrated when read (`migrate`).
SCHEMA_VERSION = 4
# Guided profile, skill levels and explicit exclusions are additive, with
# empty defaults: old documents need no migration or score change.
SKILL_LEVELS = ("beginner", "working", "advanced", "expert")
MAX_ZONES = 40
# A liked company's bonus adds to the passion axis: 20 points is already
# more than the strongest region bonus.
MAX_COMPANY_BONUS = 20
_MAX_CUSTOM_JOBS = 20
_MAX_KEYWORDS = 10

MAX_POINTS = 100
# A day rate and a duration are not points: bounds of their own.
_BOUNDS = {"min_tjm": 5000, "min_months": 60}
MAX_PROFILE = 20_000
# A monthly net pay, not a yearly salary: beyond this it is a typo.
MAX_NET_MONTHLY = 100_000
_MAX_WORDS = 60
_MAX_WORD = 60
_MAX_PAIRS = 30
# Liked companies get the blocked list's room: a career search across sport,
# music, luxury, data vendors and big tech names more than 30 employers.
_MAX_LIKED = 100
_LANGUAGE = re.compile(r"^[a-z]{2}$")

# Weights and thresholds have no default in the code: a new account takes
# those of account no. 1, the only ones measured on real ratings (88 board
# ratings, 2026-09-20).
DEFAULT_WEIGHTS = {"growth": 32, "stack": 34, "passion": 18, "money": 12,
                   "housing": 4}
DEFAULT_OFF_FAMILY_PENALTY = 22
# The penalty of an offer at a level the person does not aim for: that of a
# job "above their level" (`seniority_penalty.under`). It only plays if
# levels are chosen.
DEFAULT_LEVEL_PENALTY = 12


def _search_default(name: str):
    """The default `SearchConfig` gives a scale, as a fresh copy."""
    return SearchConfig.__dataclass_fields__[name].default_factory()


MISSION_KEYS = tuple(_search_default("mission_terms"))


@dataclass
class UserPreferences:
    """A user's expectations, as the page shows them.

    The scales are kept in the exact shape the scorer reads: that is what
    lets account no. 1 find `config.yml` again to the point. Only the job
    axis is rephrased (wanted, tolerated, excluded families).
    """
    # Job. No wanted family = no preference: no penalty.
    wanted_families: list[str] = field(default_factory=list)
    excluded_families: list[str] = field(default_factory=list)
    off_family_penalty: int = DEFAULT_OFF_FAMILY_PENALTY
    stack_known: list[str] = field(default_factory=list)
    stack_wanted: list[str] = field(default_factory=list)
    stack_known_levels: dict[str, str] = field(default_factory=dict)
    stack_wanted_levels: dict[str, str] = field(default_factory=dict)
    # Seniority. 0 = unknown: `ScoringPrefs.years_experience` is an integer.
    years_experience: int = 0
    years_required_penalty: dict[str, int] = field(default_factory=dict)
    seniority_penalty: dict[str, int] = field(
        default_factory=lambda: _search_default("seniority_penalty"))
    title_penalty: dict[str, int] = field(default_factory=dict)
    # Penalty of an offer outside the target levels (`levels`); see
    # `preferences.level_points`.
    level_penalty: int = DEFAULT_LEVEL_PENALTY
    # Contract
    contracts: list[str] = field(default_factory=lambda: list(CONTRACTS))
    mission_terms: dict[str, int] = field(
        default_factory=lambda: _search_default("mission_terms"))
    esn_ok_cdi: bool = False
    # Off by default (2026-11-30 users audit): left on, consultancy missions
    # filled the top of every account that ticked freelance. The owner keeps
    # it on through `from_config`.
    esn_ok_freelance: bool = False
    # Location (schema 3). Zones {place, radius_km, bonus, excluded} of the
    # gazetteer (`src/places.py`); the most precise one covering the offer
    # decides. `zones_only` sets aside what is outside the zones. `remote`
    # says the fate of an offer naming no place; `remote_bonus` only counts
    # for "preferred".
    zones: list[dict] = field(default_factory=list)
    zones_only: bool = False
    remote: str = "accepted"
    remote_countries: list[str] = field(default_factory=list)
    remote_bonus: int = 0
    paris_tier_ladder: dict[str, int] = field(default_factory=dict)
    grand_ouest_ceiling: int = 0
    # Mode
    onsite_days_penalty: dict[int, int] = field(default_factory=dict)
    work_mode_penalty: dict[str, int] = field(
        default_factory=lambda: _search_default("work_mode_penalty"))
    # Passion: sector -> importance from 0 to 5. The weight of the whole axis
    # stays `weights["passion"]`.
    passion_sectors: dict[str, int] = field(default_factory=dict)
    # Prestige
    tier_bonus: dict[str, int] = field(
        default_factory=lambda: _search_default("tier_bonus"))
    # Money: the floor; its importance is `weights["money"]`.
    min_salary_cdi: int | None = None
    # The financial situation (amendment no. 2). `baseline_city` must name a
    # city of `finance.cities`: without its costs, the disposable income has
    # no reference. Empty until the user has chosen it.
    current_net_monthly: int = 0
    baseline_city: str = ""
    remote_residence_city: str | None = None
    # Where the reader lives (a place id) and the longest commute they accept,
    # one way: the commute axis replaces the housing one once a home is set.
    home_place: str | None = None
    commute_max_minutes: int = 45
    # Importances, as raw weights: see `importance_of`.
    weights: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    languages: list[str] = field(default_factory=lambda: list(DEFAULT_LANGUAGES))
    # Free profile: the equivalent of `profile.yaml`, for stage 3's prompt.
    profile_text: str = ""
    profile_details: dict = field(default_factory=dict)
    # Schema v2. Jobs: those of the catalogue (`config/taxonomy.yaml`), plus
    # custom jobs {label, keywords, family}. Their family says how the offer
    # is rated; they say what is searched for.
    jobs: list[str] = field(default_factory=list)
    custom_jobs: list[dict] = field(default_factory=list)
    # Words that set an offer aside by its title (stage, manager...).
    title_exclude: list[str] = field(default_factory=list)
    # Target levels; empty = no preference.
    levels: list[str] = field(default_factory=list)
    excluded_levels: list[str] = field(default_factory=list)
    # Target countries. Only those `taxonomy.COUNTRIES` marks `collect` are
    # collected already; the others are kept for later.
    countries: list[str] = field(default_factory=lambda: ["FR"])
    # Companies: folded name -> passion bonus; and blocked names.
    companies_liked: dict[str, int] = field(default_factory=dict)
    companies_blocked: list[str] = field(default_factory=list)
    # Followed companies whose new offers are worth an alert even below the
    # threshold (the star on a company: `companies_liked` gives the bonus,
    # this the alert). Additive, empty by default.
    companies_watch: list[str] = field(default_factory=list)
    schema_version: int = SCHEMA_VERSION
    # Thresholds. "relative" by default: a new account's scores do not
    # reach 74 until everything is set, and its Telegram stayed silent
    # (audit, quarter, project 4). Account no. 1 keeps "absolute".
    threshold_mode: str = "relative"
    alert_threshold: int = 74
    digest_threshold: int = 55
    digest_size: int = 5
    # Applications to send per week; 0 = no goal. Shown in the workbench's
    # funnel, recalled on Friday's digest when it is not met.
    weekly_goal: int = 0
    # Sunday's recap on Telegram (the week's nuggets, applications, replies,
    # what is ahead). Opt-in: the bot does not nag.
    weekly_recap: bool = False
    # Pre-score above which stage 3 refines the offer. By default, the
    # digest threshold: refining what would not get in is useless.
    refine_threshold: int = 55


THRESHOLD_MODES = ("relative", "absolute")


def nothing_wanted(p) -> str | None:
    """Why an account's expectations ask for no offer, or None.

    Least privilege: an account gets what it asked for, nothing by default.
    No job (catalogue or custom) = no search and no offer; no country = the
    same. Without this, an empty list meant "no constraint": such an account
    took — and paid for — every offer collected for the others.
    """
    if not (p.jobs or p.custom_jobs):
        return "aucun_metier"
    if not p.countries:
        return "aucun_pays"
    return None


class PreferencesError(ValueError):
    """A refused field, and the sentence that says why.

    `field` names the field, or `field.key` for a value of a scale
    (`zones.0.bonus`): the page uses it to highlight the right field. None
    when the whole document is refused. `message` is shown as is: it is
    written for a human, as a `lazy` text the web layer translates.
    """

    def __init__(self, field: str | None, message: str):
        super().__init__(f"{field}: {message}" if field else message)
        self.field = field
        self.message = message


def _int(name, value, low, high, *, optional=False):
    if value is None and optional:
        return None
    # `bool` first: True is an int in Python, and would pass for 1.
    if isinstance(value, bool) or not isinstance(value, int):
        raise PreferencesError(name, lazy(
            "whole number expected, not {value}.", value=repr(value)))
    if not low <= value <= high:
        raise PreferencesError(name, lazy(
            "must be between {low} and {high}, not {value}.",
            low=low, high=high, value=value))
    return value


def _home_place(name, value):
    """A place of the gazetteer with coordinates, or None."""
    if value is None or value == "":
        return None
    from src import places
    place = places.PLACES.get(value) if isinstance(value, str) else None
    if place is None or place.lat is None:
        raise PreferencesError(name, lazy("Unknown place: {value}.", value=repr(value)))
    return value


def _bool(name, value):
    if not isinstance(value, bool):
        raise PreferencesError(name, lazy(
            "yes or no expected, not {value}.", value=repr(value)))
    return value


def _choices(name, value, allowed):
    """A closed list, returned in vocabulary order and without duplicates."""
    if not isinstance(value, list):
        raise PreferencesError(name, lazy("list expected."))
    for item in value:
        if item not in allowed:
            raise PreferencesError(name, lazy(
                "unknown value: {value} (expected: {allowed}).",
                value=repr(item), allowed=", ".join(allowed)))
    return [item for item in allowed if item in value]


def _words(name, value):
    """A free list: trimmed words, lowercased, without duplicates."""
    if not isinstance(value, list):
        raise PreferencesError(name, lazy("list expected."))
    out = []
    for item in value:
        if not isinstance(item, str):
            raise PreferencesError(name, lazy(
                "text expected, not {value}.", value=repr(item)))
        word = item.strip().lower()
        if len(word) > _MAX_WORD:
            raise PreferencesError(name, lazy(
                "“{word}…” is longer than {max} characters.",
                word=word[:20], max=_MAX_WORD))
        if word and word not in out:
            out.append(word)
    if len(out) > _MAX_WORDS:
        raise PreferencesError(name, lazy("{max} entries at most.",
                                          max=_MAX_WORDS))
    return out


def _languages(name, value):
    languages = _words(name, value)
    for code in languages:
        if not _LANGUAGE.match(code):
            raise PreferencesError(name, lazy(
                "two-letter language code expected (fr, en…), not {value}.",
                value=repr(code)))
    return languages


def _points(name, value, keys, *, int_keys=False, base=None):
    """A scale: points (0 to 100 unless bounded otherwise) on closed keys.

    `base` is what completes a partial value, as `load_config` completes
    `mission_terms` and `work_mode_penalty` with the code's defaults.
    Without `base`, a missing key is worth zero, as in the scorer.
    """
    if not isinstance(value, dict):
        raise PreferencesError(name, lazy("object expected: points per key."))
    out = dict(base or {})
    for raw, points in value.items():
        key = raw
        if int_keys:
            # JSON only has text keys: "3" is day 3.
            try:
                key = int(raw)
            except (TypeError, ValueError):
                key = None
        if key not in keys:
            raise PreferencesError(name, lazy(
                "unknown key: {value} (expected: {allowed}).",
                value=repr(raw), allowed=", ".join(str(k) for k in keys)))
        out[key] = _int(f"{name}.{raw}", points, 0,
                        _BOUNDS.get(key, MAX_POINTS))
    return out


def _pairs(name, value, *, high, max_pairs=_MAX_PAIRS):
    """Free names (cities, sectors) and a value from 0 to `high` each.

    Names are folded like `_words`: "Angers" and "angers" are the same city.
    """
    if not isinstance(value, dict):
        raise PreferencesError(name, lazy("object expected: one value per name."))
    out = {}
    for raw, points in value.items():
        key = str(raw).strip().lower()
        if not key or len(key) > _MAX_WORD:
            raise PreferencesError(name, lazy("invalid name: {value}.",
                                              value=repr(raw)))
        out[key] = _int(f"{name}.{key}", points, 0, high)
    if len(out) > max_pairs:
        raise PreferencesError(name, lazy("{max} entries at most.",
                                          max=max_pairs))
    return out


def _sectors(name, value):
    """Sector -> importance from 0 to 5, on the taxonomy's vocabulary."""
    out = {}
    for key, importance in _pairs(name, value, high=5).items():
        sector = sector_of(key)
        if sector is None:
            raise PreferencesError(name, lazy(
                "unknown sector: {value} (expected: {allowed}).",
                value=repr(key), allowed=", ".join(taxonomy.SECTORS)))
        out[sector] = importance
    return out


def _custom_jobs(name, value):
    """Custom jobs: {label, keywords, family}."""
    if not isinstance(value, list):
        raise PreferencesError(name, lazy("list expected."))
    if len(value) > _MAX_CUSTOM_JOBS:
        raise PreferencesError(name, lazy("{max} custom jobs at most.",
                                          max=_MAX_CUSTOM_JOBS))
    out = []
    for i, job in enumerate(value):
        if not isinstance(job, dict) or set(job) - {"label", "keywords", "family"}:
            raise PreferencesError(f"{name}.{i}", lazy(
                "object expected: label, keywords, family."))
        label = job.get("label")
        if not isinstance(label, str) or not label.strip() \
                or len(label.strip()) > _MAX_WORD:
            raise PreferencesError(f"{name}.{i}", lazy(
                "title missing or too long."))
        keywords = [taxonomy.fold(k) for k in
                    _words(f"{name}.{i}.keywords", job.get("keywords", []))]
        if not keywords:
            raise PreferencesError(f"{name}.{i}", lazy(
                "“{label}”: at least one keyword.", label=label.strip()))
        if len(keywords) > _MAX_KEYWORDS:
            raise PreferencesError(f"{name}.{i}", lazy(
                "{max} keywords at most.", max=_MAX_KEYWORDS))
        family = job.get("family", "autre")
        if family not in ROLE_FAMILIES:
            raise PreferencesError(f"{name}.{i}", lazy(
                "unknown family: {value}.", value=repr(family)))
        out.append({"label": label.strip(), "keywords": keywords,
                    "family": family})
    return out


def _zones(name, value):
    """Zones {place, radius_km, bonus, excluded}, on the gazetteer."""
    if not isinstance(value, list):
        raise PreferencesError(name, lazy("list expected."))
    if len(value) > MAX_ZONES:
        raise PreferencesError(name, lazy("{max} zones at most.", max=MAX_ZONES))
    out, seen = [], set()
    for i, zone in enumerate(value):
        path = f"{name}.{i}"
        if not isinstance(zone, dict) or "place" not in zone \
                or set(zone) - {"place", "radius_km", "bonus", "excluded", "modes"}:
            raise PreferencesError(path, lazy(
                "object expected: place, radius_km, bonus, excluded, modes."))
        place = places.PLACES.get(zone["place"]) \
            if isinstance(zone["place"], str) else None
        if place is None:
            raise PreferencesError(path, lazy("unknown place: {value}.",
                                              value=repr(zone["place"])))
        radius = _int(f"{path}.radius_km", zone.get("radius_km", 0), 0,
                      places.MAX_RADIUS_KM)
        if radius and place.kind != "city":
            raise PreferencesError(path, lazy(
                "“{place}”: a radius only goes around a city.",
                place=place.label))
        if (place.id, radius) in seen:
            raise PreferencesError(path, lazy("“{place}” appears twice.",
                                              place=place.label))
        seen.add((place.id, radius))
        kept = {"place": place.id, "radius_km": radius,
                "bonus": _int(f"{path}.bonus", zone.get("bonus", 0), 0,
                              MAX_POINTS),
                "excluded": _bool(f"{path}.excluded",
                                  zone.get("excluded", False))}
        # The work modes accepted in this zone ("Paris, full remote only").
        # Absent or all three: no restriction, and the key is left out so
        # documents without it stay as they were.
        modes = zone.get("modes")
        if modes is not None:
            modes = _choices(f"{path}.modes", modes, WORK_MODES)
            if not modes:
                raise PreferencesError(f"{path}.modes", lazy("at least one work mode."))
            if set(modes) != set(WORK_MODES):
                kept["modes"] = modes
        out.append(kept)
    return out


def _one_of(name, value, allowed):
    if value not in allowed:
        raise PreferencesError(name, lazy(
            "unknown value: {value} (expected: {allowed}).",
            value=repr(value), allowed=", ".join(allowed)))
    return value


def _skill_levels(name, value):
    if not isinstance(value, dict) or len(value) > _MAX_WORDS:
        raise PreferencesError(name, lazy("A technology level map is expected."))
    out = {}
    for key, level in value.items():
        words = _words(name, [key])
        if not words:
            raise PreferencesError(name, lazy("A technology name is required."))
        word = words[0]
        out[word] = _one_of(f"{name}.{word}", level, SKILL_LEVELS)
    return out


# The guided profile's free texts. `positioning` and `mobility` feed the
# notebook's interview sheet (Opportunities), each account its own.
PROFILE_TEXT_KEYS = ("headline", "positioning", "education", "goals", "team",
                     "mobility", "availability")


def _profile_details(name, value):
    if not isinstance(value, dict):
        raise PreferencesError(name, lazy("JSON object expected."))
    text_keys = PROFILE_TEXT_KEYS
    if set(value) - {*text_keys, "experiences"}:
        raise PreferencesError(name, lazy("Unknown profile field."))
    out = {key: _text(f"{name}.{key}", text).strip()
           for key, text in value.items() if key in text_keys}
    if "experiences" in value:
        rows = value["experiences"]
        if not isinstance(rows, list) or len(rows) > 20:
            raise PreferencesError(f"{name}.experiences", lazy("At most 20 experiences."))
        out["experiences"] = []
        for index, row in enumerate(rows):
            path = f"{name}.experiences.{index}"
            keys = {"role", "company", "start", "end", "highlights"}
            if not isinstance(row, dict) or set(row) - keys:
                raise PreferencesError(path, lazy("Unknown experience field."))
            clean = {key: _text(f"{path}.{key}", text).strip() for key, text in row.items()}
            for key in ("start", "end"):
                date = clean.get(key, "")
                if date and not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", date):
                    raise PreferencesError(f"{path}.{key}", lazy("Use a month in YYYY-MM format."))
            if clean.get("start") and clean.get("end") and clean["end"] < clean["start"]:
                raise PreferencesError(f"{path}.end", lazy("The end must follow the start."))
            if any(clean.values()):
                out["experiences"].append(clean)
    if len(json.dumps(out, ensure_ascii=False)) > MAX_PROFILE:
        raise PreferencesError(name, lazy("The guided profile is too long (20,000 characters maximum)."))
    return out


def _schema_version(name, value):
    if value != SCHEMA_VERSION:
        raise PreferencesError(name, lazy(
            "version {value}: only version {current} can be saved.",
            value=repr(value), current=SCHEMA_VERSION))
    return value


def _city(name, value, *, optional=False):
    """A city name, folded like the keys of `finance.cities`.

    Whether the city exists is checked in `_check_coherence`, which knows the
    list: here only the shape is judged.
    """
    if value is None and optional:
        return None
    if not isinstance(value, str):
        raise PreferencesError(name, lazy("city name expected, not {value}.",
                                          value=repr(value)))
    city = value.strip().lower()
    if len(city) > _MAX_WORD:
        raise PreferencesError(name, lazy("city name too long: {value}.",
                                          value=repr(value)))
    return city


def _text(name, value):
    if not isinstance(value, str):
        raise PreferencesError(name, lazy("text expected."))
    if len(value) > MAX_PROFILE:
        raise PreferencesError(name, lazy(
            "{length} characters, {max} at most.",
            length=len(value), max=MAX_PROFILE))
    # No strip: account no. 1's profile is YAML, and the invariant compares
    # the text to the character.
    return value


# The two reference offers of the guards in `tests/test_config.py`, taken
# as is: the form and `config.yml` obey a single rule. Passion at zero: a
# data job with no link to the passion sectors is the heart of the market,
# and the alert channel must not be closed to it.
_EXCELLENT = ScoreResult(growth=95, passion=0, stack=95, summary="",
                         language_required="en", seniority_fit="match")
_ORDINARY = ScoreResult(growth=70, passion=0, stack=80, summary="",
                        language_required="en", seniority_fit="match")


def alert_ceiling(weights: dict[str, int]) -> int:
    """The score of an excellent data job with no passion link, bonuses
    aside.

    Growth and stack at 95, money 75, housing 65. Bonuses (region, tier,
    mission) are ignored on purpose: a threshold only reachable with them
    would become a channel reserved for a few offers again.
    """
    return weighted_score(_EXCELLENT, 75, weights, 65)


def digest_floor(weights: dict[str, int]) -> int:
    """The score of a good ordinary job: growth 70, stack 80, salary and
    housing unknown. The digest must let it in.

    Assumes growth + stack + passion > 0, which `_check_coherence` checks
    before calling it.
    """
    return weighted_score(_ORDINARY, None, weights, None)


def _check_coherence(p: UserPreferences, cities=None) -> None:
    """The rules that span several fields — or the configuration."""
    if cities is not None:
        # The reference city is optional (audit bug 9): without it the money
        # axis stays unknown, as it does for an offer with no salary. Only a
        # city outside the cost table is refused, and the message no longer
        # lists the 45 raw keys: the form's own list already shows them.
        if p.baseline_city and p.baseline_city not in cities:
            raise PreferencesError("baseline_city", lazy(
                "Unknown reference city: {city}. Pick a city from the list, or "
                "leave the field empty: the disposable income then stays "
                "unknown.", city=p.baseline_city))
        if p.remote_residence_city is not None \
                and p.remote_residence_city not in cities:
            raise PreferencesError("remote_residence_city", lazy(
                "Unknown full-remote residence city: {city}. Pick a city from "
                "the list, or leave the field empty.",
                city=p.remote_residence_city))
    both = [f for f in p.wanted_families if f in p.excluded_families]
    if both:
        raise PreferencesError("excluded_families", lazy(
            "“{family}” is both wanted and excluded.", family=both[0]))
    if len(p.excluded_families) == len(ROLE_FAMILIES):
        raise PreferencesError("excluded_families", lazy(
            "All families are excluded: no offer would get through."))
    for job_id in p.jobs:
        family = taxonomy.JOBS[job_id].family
        if family in p.excluded_families:
            raise PreferencesError("jobs", lazy(
                "“{job}” belongs to an excluded family ({family}).",
                job=lazy(taxonomy.JOBS[job_id].label),
                family=lazy(taxonomy.FAMILY_LABELS[family])))
    if set(p.levels) & set(p.excluded_levels):
        raise PreferencesError("excluded_levels", lazy("A level cannot be both targeted and excluded."))
    if set(p.remote_countries) - set(p.countries):
        raise PreferencesError("remote_countries", lazy("Choose a target country before requiring full remote there."))
    for stack in ("stack_known", "stack_wanted"):
        if set(getattr(p, stack + "_levels")) - set(getattr(p, stack)):
            raise PreferencesError(stack + "_levels", lazy("Only selected technologies can have a level."))
    if not p.countries:
        raise PreferencesError("countries", lazy("At least one country."))
    if not p.contracts:
        raise PreferencesError("contracts", lazy(
            "At least one contract: permanent, freelance or both."))
    wanted = [z for z in p.zones if not z["excluded"]]
    if p.zones_only and not wanted:
        raise PreferencesError("zones_only", lazy(
            "“Only these zones”, but no wanted zone: add a zone, or untick "
            "the box."))
    excluded_countries = {
        places.PLACES[z["place"]].country for z in p.zones
        if z["excluded"] and places.PLACES[z["place"]].kind == "country"}
    if p.remote == "refused" and not wanted \
            and (p.zones_only or set(p.countries) <= excluded_countries):
        raise PreferencesError("zones", lazy(
            "All zones are excluded, and offers with no location too: no "
            "offer would get through."))
    if not p.languages:
        raise PreferencesError("languages", lazy(
            "At least one working language."))

    w = p.weights
    if w.get("growth", 0) + w.get("stack", 0) + w.get("passion", 0) == 0:
        raise PreferencesError("weights", lazy(
            "Growth, stack and passion cannot all weigh zero: an offer with "
            "no published salary would have no axis left to be judged on."))

    # The guard `test_the_alert_threshold_stays_reachable_without_passion`,
    # turned into a form rule.
    ceiling = alert_ceiling(w)
    if p.alert_threshold > ceiling:
        raise PreferencesError("alert_threshold", lazy(
            "Alert threshold {threshold} out of reach: with these weights, an "
            "excellent data job with no passion link (growth 95, stack 95, "
            "money 75, housing 65) tops out at {ceiling}. Lower the threshold "
            "to {ceiling} or less, or give less weight to passion: otherwise "
            "the alert would only go out for the passion sectors.",
            threshold=p.alert_threshold, ceiling=ceiling))
    floor = digest_floor(w)
    if p.digest_threshold > floor:
        raise PreferencesError("digest_threshold", lazy(
            "Digest threshold {threshold} too high: with these weights, a "
            "good ordinary job (growth 70, stack 80, unknown salary, no "
            "passion link) only reaches {floor}. Lower the threshold to "
            "{floor} or less.",
            threshold=p.digest_threshold, floor=floor))


# One rule per field. `test_every_field_has_a_check` holds the full list.
_CHECKS = {
    "wanted_families": lambda n, v: _choices(n, v, ROLE_FAMILIES),
    "excluded_families": lambda n, v: _choices(n, v, ROLE_FAMILIES),
    "off_family_penalty": lambda n, v: _int(n, v, 0, MAX_POINTS),
    "stack_known": _words,
    "stack_wanted": _words,
    "stack_known_levels": _skill_levels,
    "stack_wanted_levels": _skill_levels,
    "years_experience": lambda n, v: _int(n, v, 0, 50),
    "years_required_penalty": lambda n, v: _points(n, v, YEARS_STEPS),
    "seniority_penalty": lambda n, v: _points(n, v, SENIORITY_FITS),
    "title_penalty": lambda n, v: _points(n, v, TITLE_KINDS),
    "level_penalty": lambda n, v: _int(n, v, 0, MAX_POINTS),
    "contracts": lambda n, v: _choices(n, v, CONTRACTS),
    "mission_terms": lambda n, v: _points(
        n, v, MISSION_KEYS, base=_search_default("mission_terms")),
    "esn_ok_cdi": _bool,
    "esn_ok_freelance": _bool,
    "zones": _zones,
    "zones_only": _bool,
    "remote": lambda n, v: _one_of(n, v, REMOTE_MODES),
    "remote_bonus": lambda n, v: _int(n, v, 0, MAX_POINTS),
    "paris_tier_ladder": lambda n, v: _points(n, v, TIERS),
    "grand_ouest_ceiling": lambda n, v: _int(n, v, 0, 100),
    "onsite_days_penalty": lambda n, v: _points(n, v, ONSITE_DAYS, int_keys=True),
    "work_mode_penalty": lambda n, v: _points(
        n, v, WORK_MODES, base=_search_default("work_mode_penalty")),
    "passion_sectors": _sectors,
    "tier_bonus": lambda n, v: _points(n, v, TIERS),
    "min_salary_cdi": lambda n, v: _int(n, v, 0, 1_000_000, optional=True),
    "current_net_monthly": lambda n, v: _int(n, v, 0, MAX_NET_MONTHLY),
    "baseline_city": _city,
    "remote_residence_city": lambda n, v: _city(n, v, optional=True),
    "home_place": _home_place,
    "commute_max_minutes": lambda n, v: _int(n, v, 10, 240),
    # A missing axis weighs zero: that is what `weighted_score` already does.
    "weights": lambda n, v: _points(
        n, v, WEIGHT_AXES, base={axis: 0 for axis in WEIGHT_AXES}),
    "languages": _languages,
    "profile_text": _text,
    "profile_details": _profile_details,
    "threshold_mode": lambda n, v: _one_of(n, v, THRESHOLD_MODES),
    "alert_threshold": lambda n, v: _int(n, v, 0, 100),
    "digest_threshold": lambda n, v: _int(n, v, 0, 100),
    "digest_size": lambda n, v: _int(n, v, 1, 30),
    "weekly_goal": lambda n, v: _int(n, v, 0, 50),
    "weekly_recap": _bool,
    "refine_threshold": lambda n, v: _int(n, v, 0, 100),
    "jobs": lambda n, v: _choices(n, v, JOB_IDS),
    "custom_jobs": _custom_jobs,
    "title_exclude": _words,
    "levels": lambda n, v: _choices(n, v, LEVELS),
    "excluded_levels": lambda n, v: _choices(n, v, LEVELS),
    "remote_countries": lambda n, v: _choices(n, v, COUNTRIES),
    "countries": lambda n, v: _choices(n, v, COUNTRIES),
    "companies_liked": lambda n, v: _pairs(n, v, high=MAX_COMPANY_BONUS,
                                           max_pairs=_MAX_LIKED),
    "companies_blocked": _words,
    "companies_watch": _words,
    "schema_version": _schema_version,
}


def _build(data, *, strict: bool, cities=None) -> UserPreferences:
    """The expectations from a document, missing field = default.

    `strict` refuses an unknown field: that is the case of a request, where a
    typo must show. `load` turns it off to read back a document written by a
    version that had one more field.

    `cities` is the configuration's `finance.cities` table, when the caller
    knows it: only it allows checking the reference city. None means "cannot
    check here" — the case of reading back an already stored document, which
    was checked when written.
    """
    if not isinstance(data, dict):
        raise PreferencesError(None, lazy("JSON object expected."))
    unknown = sorted(set(data) - set(_CHECKS))
    if unknown and strict:
        raise PreferencesError(unknown[0], lazy("unknown field."))
    p = UserPreferences()
    for name, rule in _CHECKS.items():
        if name in data:
            setattr(p, name, rule(name, data[name]))
    _check_coherence(p, cities)
    return p


def validate(data: dict, *, cities=None) -> UserPreferences:
    """The form's single schema. Raises `PreferencesError(field, message)`.

    A missing field takes its default value: `PUT /board/api/preferences`
    replaces the whole document, and the page always sends every field.

    `cities`: the known cities of `finance.cities`. Callers that have the
    configuration at hand (the route, `from_config`) pass it; without it, the
    reference city is only checked in its shape.
    """
    return _build(data, strict=True, cities=cities)


def to_dict(p: UserPreferences) -> dict:
    """The JSON document: what is stored, and what the page receives."""
    data = asdict(p)
    data["onsite_days_penalty"] = {
        str(days): points for days, points in sorted(p.onsite_days_penalty.items())
    }
    return data


# --- the translation ---------------------------------------------------------

def _role_penalty(p: UserPreferences) -> dict[str, int]:
    """Wanted: 0. Tolerated or excluded: `off_family_penalty`. None wanted: {}.

    The empty dictionary rather than seven zeros: that is what a config
    without `role_penalty` carries, and `preferences.role_points` reads it as
    "no rule". An excluded family keeps its penalty: the hard filter sets it
    aside, and if that filter ever fails, it stays penalised.
    """
    if not p.wanted_families:
        return {}
    return {family: 0 if family in p.wanted_families else p.off_family_penalty
            for family in ROLE_FAMILIES}


def profile_background(p) -> str:
    """Free and guided background, for refinement and application letters."""
    lines = []
    details = getattr(p, "profile_details", {})
    for key in PROFILE_TEXT_KEYS:
        if details.get(key):
            lines.append(f"{key.capitalize()}: {details[key]}")
    for experience in details.get("experiences", ()):
        lines.append("Experience: " + json.dumps(experience, ensure_ascii=False))
    text = p.profile_text or ""
    if lines:
        guided = "Guided background:\n" + "\n".join(lines)
        return f"{text}\n\n{guided}" if text else guided
    return text


def _remote_bonus(remote: str, bonus: int) -> int:
    """The bonus of an offer with no location: only if it is preferred."""
    return bonus if remote == "preferred" else 0


def to_scoring(p: UserPreferences) -> ScoringPrefs:
    """The expectations in the shape the scorer reads. Copies, not views."""
    return ScoringPrefs(
        weights=dict(p.weights),
        seniority_penalty=dict(p.seniority_penalty),
        mission_terms=dict(p.mission_terms),
        work_mode_penalty=dict(p.work_mode_penalty),
        tier_bonus=dict(p.tier_bonus),
        preferences=PreferenceConfig(
            zones=[dict(z) for z in p.zones],
            remote_bonus=_remote_bonus(p.remote, p.remote_bonus),
            title_penalty=dict(p.title_penalty),
            paris_tier_ladder=dict(p.paris_tier_ladder),
            role_penalty=_role_penalty(p),
            years_required_penalty=dict(p.years_required_penalty),
            years_experience=p.years_experience,
            onsite_days_penalty=dict(p.onsite_days_penalty),
            grand_ouest_ceiling=p.grand_ouest_ceiling,
            levels=list(p.levels),
            level_penalty=p.level_penalty,
            companies_liked=dict(p.companies_liked),
        ),
        alert_threshold=p.alert_threshold,
        digest_threshold=p.digest_threshold,
        digest_size=p.digest_size,
        threshold_mode=p.threshold_mode,
        excluded_role_families=list(p.excluded_families),
        contracts=[JOB_CONTRACTS[c] for c in p.contracts],
        esn_ok_cdi=p.esn_ok_cdi,
        esn_ok_freelance=p.esn_ok_freelance,
        zones_only=p.zones_only,
        remote=p.remote,
        languages=list(p.languages),
        profile_text=p.profile_text,
        profile_details=copy.deepcopy(p.profile_details),
        stack_known_levels=dict(p.stack_known_levels),
        stack_wanted_levels=dict(p.stack_wanted_levels),
        excluded_levels=list(p.excluded_levels),
        remote_countries=list(p.remote_countries),
        stack_known=list(p.stack_known),
        stack_wanted=list(p.stack_wanted),
        passion_sectors=dict(p.passion_sectors),
        years_experience=p.years_experience,
        min_salary_cdi=p.min_salary_cdi,
        refine_threshold=p.refine_threshold,
        current_net_monthly=p.current_net_monthly,
        baseline_city=p.baseline_city,
        remote_residence_city=p.remote_residence_city,
        home_place=p.home_place,
        commute_max_minutes=p.commute_max_minutes,
        jobs=list(p.jobs),
        custom_jobs=[dict(j, keywords=list(j["keywords"])) for j in p.custom_jobs],
        title_exclude=list(p.title_exclude),
        levels=list(p.levels),
        countries=list(p.countries),
        wants_nothing=nothing_wanted(p),
        companies_liked=dict(p.companies_liked),
        companies_blocked=list(p.companies_blocked),
    )


# --- the importance scale ----------------------------------------------------

# The step of the page's 0-5 slider. 7 keeps the maximum (35) in the order
# of magnitude of the current weights. It is only an input aid: no 0-5 scale
# gives back 32/34/18/12/4 (see
# `test_no_zero_to_five_scale_gives_back_the_owner_weights`), so the saved
# field stays the raw weight.
IMPORTANCE_STEP = 7


def importance_of(weight: int) -> int:
    """The slider position for a weight: 32 -> 5, 18 -> 3, 4 -> 1."""
    return max(0, min(5, round(weight / IMPORTANCE_STEP)))


def weight_of(importance: int) -> int:
    """The weight the slider writes when moved."""
    return importance * IMPORTANCE_STEP


# --- the prefill of account no. 1 --------------------------------------------

def _families_from_penalty(role_penalty: dict[str, int]) -> tuple[list[str], int]:
    """(wanted families, penalty of the others), or ValueError if it cannot
    be expressed.

    The form says "wanted" (0) or "tolerated" (a single penalty). A scale
    with several penalties, or one that forgets a family, would only
    translate by changing the score: it is refused rather than flattened
    silently.
    """
    if not role_penalty:
        return [], DEFAULT_OFF_FAMILY_PENALTY
    role_penalty = taxonomy.expand_role_penalty(role_penalty)
    if set(role_penalty) != set(ROLE_FAMILIES):
        raise ValueError(
            "role_penalty must name every family of src.llm.ROLE_FAMILIES "
            f"to be taken up by the form, not {sorted(role_penalty)}")
    penalties = {points for points in role_penalty.values() if points}
    if len(penalties) > 1:
        raise ValueError(
            "role_penalty carries several penalties "
            f"({sorted(penalties)}): the form only expresses one")
    wanted = [f for f in ROLE_FAMILIES if role_penalty[f] == 0]
    return wanted, (penalties.pop() if penalties else DEFAULT_OFF_FAMILY_PENALTY)


def from_config(cfg: Config, profile_text: str) -> UserPreferences:
    """The expectations of account no. 1, translated from `config.yml` and
    the profile.

    Each scale is copied as is, so that
    `to_scoring(from_config(cfg, profile)) == ScoringPrefs.from_config(cfg,
    profile_text=profile)`. The facts about the candidate (stack, passion,
    years, floor, refine threshold) come from `candidate_facts`, the same
    source as `ScoringPrefs.from_config`.

    The result goes through `validate`: a config the form would refuse (an
    unreachable alert threshold, for instance) raises `PreferencesError`
    here rather than being stored.
    """
    s = cfg.search
    prefs = s.preferences
    wanted, penalty = _families_from_penalty(prefs.role_penalty)

    return validate({
        "wanted_families": wanted,
        "excluded_families": [],
        "off_family_penalty": penalty,
        "years_required_penalty": dict(prefs.years_required_penalty),
        "seniority_penalty": dict(s.seniority_penalty),
        "title_penalty": dict(prefs.title_penalty),
        "contracts": list(CONTRACTS),
        "mission_terms": dict(s.mission_terms),
        "esn_ok_cdi": False,
        "esn_ok_freelance": True,
        **owner_zones(cfg),
        "paris_tier_ladder": dict(prefs.paris_tier_ladder),
        "grand_ouest_ceiling": prefs.grand_ouest_ceiling,
        # Integer keys accepted by `_points(int_keys=True)`.
        "onsite_days_penalty": dict(prefs.onsite_days_penalty),
        "work_mode_penalty": dict(s.work_mode_penalty),
        "tier_bonus": dict(s.tier_bonus),
        "weights": dict(s.weights),
        "languages": list(DEFAULT_LANGUAGES),
        "profile_text": profile_text,
        "threshold_mode": "absolute",
        "alert_threshold": s.alert_threshold,
        "digest_threshold": s.digest_threshold,
        "digest_size": s.digest_size,
        **candidate_facts(cfg, profile_text),
        **owner_search_facts(cfg),
    }, cities=cfg.finance.cities)


# --- migrating stored documents ----------------------------------------------

def _migrate_v1(data: dict) -> dict:
    """A batch 3 document (without `schema_version`) to schema 2.

    - The families added to the taxonomy inherit the status of their
      original family: "autre" wanted makes "backend" wanted. Scores do not
      move.
    - The jobs are those of the catalogue in the families the person had
      explicitly wanted; none in those they only inherited, otherwise wanting
      "autre" would search for all of software development.
    - Passion sectors are folded onto the closed vocabulary; a sector it
      does not know is dropped, and logged.
    """
    out = dict(data)
    wanted = [f for f in data.get("wanted_families") or [] if f in ROLE_FAMILIES]
    excluded = [f for f in data.get("excluded_families") or [] if f in ROLE_FAMILIES]
    out["wanted_families"] = [f for f in ROLE_FAMILIES
                              if f in wanted or taxonomy.LEGACY[f] in wanted
                              and f not in excluded]
    out["excluded_families"] = [f for f in ROLE_FAMILIES
                                if f in excluded or taxonomy.LEGACY[f] in excluded
                                and f not in out["wanted_families"]]
    out.setdefault("jobs", [j.id for j in taxonomy.JOBS.values()
                            if j.family in wanted])
    passions = {}
    for name, importance in (data.get("passion_sectors") or {}).items():
        sector = sector_of(name)
        if sector is None:
            logger.warning("expectations migration: passion sector %r "
                           "dropped, missing from the taxonomy", name)
            continue
        passions[sector] = importance
    out["passion_sectors"] = passions
    out["schema_version"] = 2
    return out


def _migrate_v2(data: dict) -> dict:
    """A schema 2 document to schema 3: region and cities as zones.

    `zones_from_legacy` keeps every offer's points. A city the gazetteer does
    not know loses its bonus (logged).
    """
    out = dict(data)
    location = zones_from_legacy(out.pop("region_bonus", None),
                                 out.pop("city_bonus", None),
                                 out.pop("excluded_zones", None))
    for name, value in location.items():
        out.setdefault(name, value)
    out["schema_version"] = 3
    return out


# Schema 3's merged levels, and the level each one gained in schema 4.
_SPLIT_LEVELS = {"internship": "apprenticeship", "lead": "staff"}


def _migrate_v3(data: dict) -> dict:
    """A schema 3 document to schema 4: the split levels keep their meaning.

    "internship" meant internship or apprenticeship, "lead" meant lead or
    staff: a document that targeted or excluded one of them now names both,
    so no offer changes side.
    """
    out = dict(data)
    for name in ("levels", "excluded_levels"):
        levels = out.get(name)
        if not isinstance(levels, list):
            continue
        split = []
        for level in levels:
            split.append(level)
            added = _SPLIT_LEVELS.get(level)
            if added and added not in levels:
                split.append(added)
        out[name] = split
    out["schema_version"] = 4
    return out


def migrate(data: dict) -> dict:
    """A stored document, brought to the current schema. Pure: no database,
    no config."""
    if not isinstance(data, dict):
        return data
    if data.get("schema_version", 1) < 2:
        data = _migrate_v1(data)
    if data.get("schema_version") < 3:
        data = _migrate_v2(data)
    if data.get("schema_version") < 4:
        data = _migrate_v3(data)
    return data


# --- storage -----------------------------------------------------------------
# `db._conn()` like `UserRepository`: one connection per operation, foreign
# keys on, so `ON DELETE CASCADE` plays when an account is deleted.

def load(db, user_id: int) -> UserPreferences:
    """The saved expectations, or the defaults if the user said nothing.

    Non-strict read: a field removed by a later version is ignored. A value
    that became invalid raises `PreferencesError`: a visible error beats a
    score computed on truncated expectations.
    """
    with db._conn() as conn:
        row = conn.execute(
            "SELECT data FROM user_preferences WHERE user_id = ?", (user_id,)
        ).fetchone()
    if row is None:
        return UserPreferences()
    return _build(migrate(json.loads(row["data"])), strict=False)


def saved_at(db, user_id: int) -> str | None:
    """The time of the last save, None if never: the page uses it to show
    the first-visit welcome.
    """
    with db._conn() as conn:
        row = conn.execute(
            "SELECT updated_at FROM user_preferences WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    return row["updated_at"] if row else None


def served(db, users) -> list:
    """The active accounts among `users` that have saved their preferences.

    An account that never saved its form has no role, so it "constrains
    nothing" and would want every job: it would make the pre-LLM gate let
    everything through and pay, with the others, for annotations nobody asked
    for. It is therefore not served (it neither drives collection, nor takes
    or pays for an annotation, nor gets stage 2 or 3 scores) until it saves;
    the next cycle then takes it into account. Order is kept.

    Lives here, next to `saved_at`: `users` cannot import this module.
    """
    return [user for user in users
            if user.is_active and saved_at(db, user.id) is not None]


def save(db, user_id: int, p: UserPreferences) -> None:
    """Writes the expectations, validated again: the database only holds what
    the page would have accepted, whoever the caller.
    """
    data = to_dict(validate(to_dict(p)))
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db._conn() as conn:
        conn.execute(
            """INSERT INTO user_preferences (user_id, data, updated_at)
               VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                   data = excluded.data, updated_at = excluded.updated_at""",
            (user_id, json.dumps(data, ensure_ascii=False), now),
        )


def ensure_owner_preferences(db, cfg: Config, profile_text: str) -> bool:
    """Prefills account no. 1 from `config.yml` and the profile, once.

    Called on every start, it only writes if user no. 1 exists and has not
    saved anything yet: what they set from the page is never overwritten.
    Returns True if it wrote.

    A config the form refuses is logged, not raised: the bot must start, and
    as long as `multi_user_scoring` is false it is the config, not this
    document, that rates its offers.
    """
    if UserRepository(db).get(OWNER_USER_ID) is None:
        return False
    if saved_at(db, OWNER_USER_ID) is not None:
        return upgrade_owner_preferences(db, cfg)
    try:
        prefs = from_config(cfg, profile_text)
    except ValueError as exc:   # PreferencesError inherits from it
        logger.error("expectations of account no. 1 not prefilled: %s", exc)
        return False
    save(db, OWNER_USER_ID, prefs)
    logger.info("expectations of account no. 1 prefilled from config.yml")
    return True


def _stored_version(db, user_id: int) -> int | None:
    with db._conn() as conn:
        row = conn.execute(
            "SELECT data FROM user_preferences WHERE user_id = ?", (user_id,)
        ).fetchone()
    if row is None:
        return None
    return json.loads(row["data"]).get("schema_version", 1)


def upgrade_owner_preferences(db, cfg: Config) -> bool:
    """Brings account no. 1's document from schema 1 to the current schema
    once, with ITS criteria.

    The generic migration does not know `config.yml`: it would give account
    no. 1 the jobs of its wanted families, not its thirteen search terms.
    Here, jobs, excluded words, countries and blocked companies come from
    `owner_search_facts`; everything set from the page is kept. Returns True
    if it wrote.
    """
    if _stored_version(db, OWNER_USER_ID) != 1:
        return False
    prefs = load(db, OWNER_USER_ID)
    for name, value in owner_search_facts(cfg).items():
        setattr(prefs, name, value)
    try:
        save(db, OWNER_USER_ID, prefs)
    except ValueError as exc:   # PreferencesError inherits from it
        logger.error("expectations of account no. 1 not migrated: %s", exc)
        return False
    logger.info("expectations of account no. 1 migrated to schema %d",
                SCHEMA_VERSION)
    return True
