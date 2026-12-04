"""The search plan: what collection asks of the sources.

Batch 5 of open expectations. Collection no longer takes everything to filter
afterwards: the queries sent to the driven sources (France Travail here, the
others through extensions) derive from the accounts' expectations. A query is
a `Query`: a source, a term, a country, a place (or the whole country), and
the accounts asking for it.

Construction (`build_plan`):

- **Accounts kept**: active and under budget (`budget.can_spend`). The pause
  cuts notifications, not collection. With the `multi_user_scoring` flag
  down, only account no. 1 is served, so only it drives collection.
- **Terms**: the `search` terms of the catalogue jobs, then the title of the
  custom jobs. Folded and deduplicated: two accounts wanting "data engineer"
  share a query.
- **Places**, depending on what the source can filter: one `Planner` per
  source decides. France Travail searches the whole country, except for an
  "only these zones" account: its departments, five per query. A source that
  searches around a place gets the account's circles (`zone_circles`): its
  preferred zones, or the country tiled with circles centred on the biggest
  cities; overlapping circles merge (`merge_circles`).
- **Contracts**: only those at least one requesting account accepts.
- **Countries**: only those `config/taxonomy.yaml` marks `collect`.

Then `select` applies the quotas (`sources.<src>.max_queries_per_cycle`) with
rotation: first the queries asked by the most accounts, then those that ran the
longest time ago. `search_plan_runs` keeps, per query, the last run and what it
brought: fetched, new, through the pre-LLM gate.

The pre-LLM gate itself lives in `personal_scoring.annotation_takers`; this
module gives it `title_wanted`, the title test on the jobs.
"""
from __future__ import annotations

import logging
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from src.i18n import lazy
from src import places, taxonomy
from src.taxonomy import fold

logger = logging.getLogger(__name__)

# The core's own driven source, by query id. Others come from extensions
# (`Planner`); a query id may carry a variant after a colon
# (`<source>:<site>`, `<source>:<contract>`).
FRANCE_TRAVAIL = "francetravail"
# France Travail only serves France.
_FT_COUNTRIES = {"FR"}
ADZUNA = "adzuna"
INFOJOBS = "infojobs"
# The countries each national API serves (see their sources).
_ADZUNA_COUNTRIES = {"GB", "DE", "NL", "IT", "ES", "BE"}
_INFOJOBS_COUNTRIES = {"ES"}

# Tiling a region or a country only keeps as centres the cities of at least
# 20,000 inhabitants: that is where the offers are, and tiling every village
# would multiply the most expensive queries. Measured on 2026-10-09: mainland
# France fits in 16 circles of 161 km.
PAVING_MIN_POPULATION = 20_000
# The smallest circle asked around a city, in km: an "Angers, 0 km" zone still
# asks for the immediate ring.
CITY_MIN_RADIUS_KM = 25
# France Travail accepts a list of departments, five at most.
FT_DEPTS_PER_QUERY = 5

# A cycle every 6 h (`scheduler.build_scheduler`).
CYCLES_PER_MONTH = 120
# What a query never run is assumed to get through the gate on each run, for
# lack of history on its source. One: on each pass, a query mostly sees again
# what it already fetched. It is only a bootstrap; `search_plan_runs` replaces
# it from the first cycles.
DEFAULT_PASSED_PER_RUN = 1.0
# The cost of an annotation without history: tokens of a measured order of
# magnitude (annotation prompt and ad, short JSON answer).
ANNOTATION_TOKENS = (3000, 400)
_UNIT_COST_WINDOW_DAYS = 30
_UNIT_COST_MIN_SAMPLES = 20

# Themes of the catalogue boards (`config.yml › companies`) that only speak to
# a passion. The others (data, prestige) stay read for everyone.
_PASSION_THEMES = {"music": {"musique"}, "football": {"football", "sport"}}


@dataclass(frozen=True)
class Query:
    """A query to a source. `users` serves rotation and the estimate."""
    source: str                 # query id: francetravail, or an extension's
    term: str
    country: str
    place: places.Place | None = None   # None: the whole country
    radius_km: int = 0
    depts: tuple[str, ...] = ()        # France Travail
    contracts: frozenset[str] = frozenset()
    users: frozenset[int] = frozenset()

    @property
    def family(self) -> str:
        return self.source.split(":", 1)[0]

    @property
    def key(self) -> str:
        """The identity of what is asked, without the requesters: it is the key
        of `search_plan_runs`."""
        if self.place is not None:
            spot = self.place.id
        elif self.depts:
            spot = "dept:" + ",".join(self.depts)
        else:
            spot = "national"
        return f"{self.source}|{fold(self.term)}|{self.country}|{spot}|{self.radius_km}"

    @property
    def where(self) -> str:
        """The place, readable: "France", "Nantes (44) +161 km", "departments
        44, 49"."""
        if self.place is not None:
            radius = f" +{self.radius_km} km" if self.radius_km else ""
            return f"{self.place.label}{radius}"
        if self.depts:
            return lazy("departments {depts}", depts=", ".join(self.depts))
        if self.country in places.COUNTRY_NAMES:
            return lazy(places.COUNTRY_NAMES[self.country])
        return places.country_place(self.country).name


@dataclass(frozen=True)
class Wish:
    """What an account asks of collection, drawn from its expectations."""
    user_id: int
    terms: tuple[str, ...]
    # The main term of each job (its first `search`, the title of a custom
    # job): what the most expensive sources and the boards searching by
    # keyword receive.
    primary: tuple[str, ...]
    countries: tuple[str, ...]
    zones: tuple[dict, ...]          # not excluded, in a collected country
    zones_only: bool
    contracts: frozenset[str]        # permanent | contractor
    sectors: frozenset[str] = frozenset()


@dataclass
class Settings:
    """Collection settings from `config.yml`, for the plan."""
    # Query id (`francetravail`, an extension's `<source>:<site>`) -> queries
    # per cycle. A missing source is not driven.
    quotas: dict[str, int] = field(default_factory=dict)
    # Who turns wishes into queries. Empty: the core's and the extensions'
    # with their defaults (`default_planners`).
    planners: tuple = ()
    # Terms passed to the boards that search by keyword (Workday...).
    board_terms: int = 2
    # The annotation model's price, euros per million tokens
    # (`llm.scoring_price_eur_per_mtok`): for the preview's estimate.
    prices: dict[str, float] = field(default_factory=dict)

    @property
    def sources(self) -> set[str]:
        return set(self.quotas)

    def quota(self, source: str) -> int:
        return self.quotas.get(source, 0)


class Planner:
    """Turns what the accounts ask into one source's queries.

    `plan` gets, for one term and one country, the accounts asking it there
    (`askers`) and those for whom it is a main term (`principal`), plus the
    query ids switched on this cycle. An extension registers its own
    (`extensions.Registry.add_planner`).
    """

    def quotas(self) -> dict[str, int]:
        return {}

    def plan(self, term_text: str, cc: str, askers: list[Wish],
             principal: list[Wish], active: set[str]) -> list[Query]:
        return []


class FranceTravailPlanner(Planner):
    def __init__(self, cfg=None):
        self.cfg = cfg

    def quotas(self) -> dict[str, int]:
        section = getattr(self.cfg, "francetravail", None)
        if section is None or not section.enabled:
            return {}
        return {FRANCE_TRAVAIL: section.max_queries_per_cycle}

    def plan(self, term_text, cc, askers, principal, active) -> list[Query]:
        cdi = [w for w in askers if "permanent" in w.contracts]
        if FRANCE_TRAVAIL not in active or cc not in _FT_COUNTRIES or not cdi:
            return []
        if any(not w.zones_only for w in cdi) or any(
                places.PLACES[z["place"]].kind == "country"
                for w in cdi for z in w.zones):
            return [Query(FRANCE_TRAVAIL, term_text, cc,
                          contracts=frozenset({"permanent"}), users=ids_of(cdi))]
        par_dept: dict[str, set[int]] = {}
        for w in cdi:
            for zone in w.zones:
                for dept in _ft_depts(zone):
                    par_dept.setdefault(dept, set()).add(w.user_id)
        depts = sorted(par_dept)
        out = []
        for i in range(0, len(depts), FT_DEPTS_PER_QUERY):
            batch = tuple(depts[i:i + FT_DEPTS_PER_QUERY])
            out.append(Query(FRANCE_TRAVAIL, term_text, cc, depts=batch,
                             contracts=frozenset({"permanent"}),
                             users=frozenset().union(*(par_dept[d] for d in batch))))
        return out


class NationalApiPlanner(Planner):
    """An official API searched by term over a whole country, newest first:
    Adzuna, InfoJobs. The accounts' zones sort what comes back; a query per
    city would multiply calls a free quota counts."""

    def __init__(self, source: str, countries: set[str], cfg=None):
        self.source = source
        self.countries = countries
        self.cfg = cfg

    def quotas(self) -> dict[str, int]:
        section = getattr(self.cfg, self.source, None)
        if section is None or not section.enabled:
            return {}
        return {self.source: section.max_queries_per_cycle}

    def plan(self, term_text, cc, askers, principal, active) -> list[Query]:
        if self.source not in active or cc not in self.countries or not askers:
            return []
        return [Query(self.source, term_text, cc, contracts=contracts_of(askers),
                      users=ids_of(askers))]


def default_planners(cfg=None) -> tuple:
    """The core's planner and every extension's, built from `cfg` (or with
    their defaults)."""
    from src import extensions

    return (FranceTravailPlanner(cfg),
            NationalApiPlanner(ADZUNA, _ADZUNA_COUNTRIES, cfg),
            NationalApiPlanner(INFOJOBS, _INFOJOBS_COUNTRIES, cfg),
            *(factory(cfg) for factory in extensions.current().planner_factories))


def settings_from_config(cfg) -> Settings:
    """The quotas of the enabled sources. France Travail without its secrets is
    removed by `main.build_sources`; it stays counted here, which only affects
    the preview's estimate."""
    planners = default_planners(cfg)
    quotas: dict[str, int] = {}
    for planner in planners:
        quotas.update(planner.quotas())
    return Settings(quotas=quotas, planners=planners,
                    board_terms=cfg.board_search_terms,
                    prices=dict(cfg.llm.scoring_price_eur_per_mtok))


# --- from expectations to wishes ---------------------------------------------

COLLECT_COUNTRIES = tuple(code for code, cc in taxonomy.COUNTRIES.items()
                          if cc.get("collect"))

_CONTRACT_KINDS = {"cdi": "permanent", "permanent": "permanent",
                   "freelance": "contractor", "contractor": "contractor"}


def _dedup(terms) -> tuple[str, ...]:
    seen, out = set(), []
    for term_text in terms:
        folded = fold(term_text)
        if folded and folded not in seen:
            seen.add(folded)
            out.append(str(term_text).strip())
    return tuple(out)


def search_terms(sp, *, primary: bool = False) -> tuple[str, ...]:
    """The terms an account sends to the sources: the `search` terms of its
    catalogue jobs (only the first one if `primary`), then the title of its
    custom jobs (their keywords serve to recognise a title, not to search)."""
    term_list = [t for job in sp.jobs if job in taxonomy.JOBS
              for t in taxonomy.JOBS[job].search[:1 if primary else None]]
    term_list += [c["label"] for c in sp.custom_jobs]
    return _dedup(term_list)


def wish_of(user_id: int, sp) -> Wish:
    # Least privilege: no country ticked asks for no country at all, never
    # "every collected one" — eight are, and an empty list would have queried
    # all of Europe. With no job either, `search_terms` is empty: no query.
    wanted = list(sp.countries)
    cc = tuple(c for c in wanted if c in COLLECT_COUNTRIES)
    ignores = [c for c in wanted if c not in COLLECT_COUNTRIES]
    if ignores:
        logger.debug("plan: account %s, countries not collected yet %s",
                     user_id, ignores)
    zones = tuple(
        z for z in (getattr(sp.preferences, "zones", None) or [])
        if not z.get("excluded") and z["place"] in places.PLACES
        and places.PLACES[z["place"]].country in cc)
    contract_kinds = frozenset(_CONTRACT_KINDS.get(str(c).lower(), str(c).lower())
                         for c in sp.contracts) or frozenset({"permanent",
                                                              "contractor"})
    return Wish(user_id=user_id, terms=search_terms(sp),
                primary=search_terms(sp, primary=True), countries=cc,
                zones=zones, zones_only=bool(getattr(sp, "zones_only", False))
                and bool(zones),
                contracts=contract_kinds,
                sectors=frozenset(s for s, n in sp.passion_sectors.items() if n))


# --- the pre-LLM gate's title test -------------------------------------------

_PUNCT = re.compile(r"[^\w]+")

# Inclusive writing glued to a word: "ingenieur(e)", "developpeur(se)",
# "ingenieur.e", "developpeur·se", "ingenieur-e", "developpeur/euse", their
# plurals ("ingenieur(e)s", "ingenieur.e.s") and "ingenieur (e)". Folded, they
# would split the word ("ingenieur e ia") and hide the role; dropped, "ingenieur ia" matches.
# Narrow on purpose: only after a word character and not followed by another
# one, so a standalone "e" or ".es" in "node.es" stays untouched.
_INCLUSIVE = re.compile(
    r"(?<=\w)(?:\s?\((?:e|se|euse)\)s?|[./\u00b7-](?:e|se|euse)(?:[.\u00b7]s)?)(?!\w)")


# Tokens whose letters are punctuation: left to `_PUNCT`, "c#" and "c++" would
# both become "c" (a prefix of "commercial", "chef", "comptable") and ".net"
# "net" (a prefix of "network"). They are turned into stable words first.
# `.net` only counts at a word start or after "asp"; "Node.js" and "Next.js"
# are not touched.
_SYMBOL_WORDS = (
    (re.compile(r"(?<!\w)c#"), "csharp"),
    (re.compile(r"(?<!\w)c\+\+"), "cplusplus"),
    (re.compile(r"(?<!\w)asp\.net(?!\w)"), "asp dotnet"),
    (re.compile(r"(?<!\w)\.net(?!\w)"), "dotnet"),
)


def _plain_title(title: str) -> str:
    """The title as the gate compares it: folded, "c#", "c++" and ".net"
    spelled as words, without inclusive suffixes, punctuation as spaces."""
    text = _INCLUSIVE.sub("", fold(title))
    for pattern, word in _SYMBOL_WORDS:
        text = pattern.sub(word, text)
    return _PUNCT.sub(" ", text)


def _reasons(sp) -> list[str]:
    reasons = []
    for job in sp.jobs:
        kind = taxonomy.JOBS.get(job)
        if kind is not None:
            reasons += list(kind.match) + [fold(t) for t in kind.search]
    for custom in sp.custom_jobs:
        reasons += list(custom.get("keywords") or []) + [fold(custom["label"])]
    # The patterns go through the title's normalisation, so a role typed as
    # "Développeur(se) Python" still meets the title it is compared with.
    return sorted({_plain_title(m).strip() for m in reasons} - {""})


def title_wanted(title: str, sp) -> bool:
    """Does the title name one of the account's jobs?

    The patterns (the catalogue's `match` and `search`, custom jobs' keywords
    and title) are compared folded, at the start of a word: "data engineer"
    recognises "Senior Data Engineering Lead". An account with no job at all
    constrains nothing.
    """
    reasons = _reasons(sp)
    if not reasons:
        return True
    text = " " + _plain_title(title) + " "
    return any(f" {m}" in text for m in reasons)


# --- the plan ----------------------------------------------------------------

def _tile(place_id: str, radius_km: int) -> list[places.Place]:
    """The centres of the `radius_km` circles covering a place: the biggest
    cities, each more than one radius away from the previous ones."""
    cities = places.cities_of(place_id)
    spot = places.PLACES[place_id]
    large = [v for v in cities if v.population >= PAVING_MIN_POPULATION
               and (spot.kind != "country" or v.metropolitan)] or list(cities[:1])
    centres: list[places.Place] = []
    for city in large:
        if all(places.haversine_km(city.lat, city.lon, c.lat, c.lon) > radius_km
               for c in centres):
            centres.append(city)
    return centres


def _circles(wish: Wish, radius_km: int) -> list[tuple[places.Place, int]]:
    """An account's circles for a source searching around a place: its zones
    (all of them if it only wants them, the preferred ones otherwise), or the
    whole country tiled with circles of `radius_km`."""
    if wish.zones_only:
        zones = list(wish.zones)
    else:
        zones = [z for z in wish.zones if (z.get("bonus") or 0) > 0]
    circle_list = []
    covered = set()
    for zone in zones:
        spot = places.PLACES[zone["place"]]
        covered.add(spot.country)
        if spot.kind == "city":
            circle_list.append((spot, max(zone.get("radius_km") or 0,
                                      CITY_MIN_RADIUS_KM)))
        else:
            circle_list += [(c, radius_km) for c in _tile(spot.id, radius_km)]
    for cc in wish.countries:
        if cc not in covered and not wish.zones_only:
            circle_list += [(c, radius_km)
                        for c in _tile(f"{cc.lower()}:country:{cc.lower()}",
                                       radius_km)]
    return circle_list


def _merge(circles: list[tuple[places.Place, int, set[int]]], max_km: int):
    """Merges circles: a circle contained in another gives it its requesters;
    two close circles become an enclosing circle, centred on the biggest city,
    as long as its radius stays under `max_km`."""
    kept: list[list] = []
    for city, reach, users in sorted(
            circles, key=lambda c: (-c[1], -c[0].population, c[0].id)):
        for keeper in kept:
            d = places.haversine_km(city.lat, city.lon, keeper[0].lat, keeper[0].lon)
            if d + reach <= keeper[1]:
                keeper[2] |= users
                break
            if d + reach <= max_km:
                keeper[1] = math.ceil(d + reach)
                keeper[2] |= users
                break
        else:
            kept.append([city, reach, set(users)])
    return kept


def _ft_depts(zone: dict) -> set[str]:
    spot = places.PLACES[zone["place"]]
    if spot.kind == "dept":
        return {spot.dept}
    if spot.kind == "region":
        return {p.dept for p in places.PLACES.values()
                if p.kind == "dept" and p.region == spot.id}
    if spot.kind == "city":
        return {v.dept for v in places.within(spot, zone.get("radius_km") or 0)} \
            | {spot.dept}
    return set()


def build_plan(wishes: list[Wish], settings: Settings) -> list[Query]:
    """All the queries the wishes ask of the enabled sources."""
    plan: list[Query] = []
    active = settings.sources
    planners = settings.planners or default_planners()
    term_list = _dedup(t for w in wishes for t in w.terms)
    for term_text in term_list:
        askers = [w for w in wishes
                      if fold(term_text) in {fold(t) for t in w.terms}]
        principal = [w for w in askers
                     if fold(term_text) in {fold(t) for t in w.primary}]
        for cc in COLLECT_COUNTRIES:
            here = [w for w in askers if cc in w.countries]
            if not here:
                continue
            main_here = [w for w in principal if cc in w.countries]
            for planner in planners:
                plan += planner.plan(term_text, cc, here, main_here, active)
    return plan


def _contracts(wishes) -> frozenset[str]:
    return frozenset().union(*(w.contracts for w in wishes))


def _ids(wishes) -> frozenset[int]:
    return frozenset(w.user_id for w in wishes)


def _merge_any(circle_list):
    """`_merge` for circles around any place, not only cities."""
    cities = [c for c in circle_list if c[0].kind == "city"]
    others: dict[tuple[str, int], list] = {}
    for spot, reach, users in circle_list:
        if spot.kind != "city":
            others.setdefault((spot.id, reach), [spot, reach, set()])[2] |= users
    return [tuple(c) for c in _merge(cities, places.MAX_RADIUS_KM)] + \
        [tuple(c) for c in others.values()]


# The helpers an extension's planner builds its queries with.
zone_circles = _circles
merge_circles = _merge
merge_any = _merge_any
contracts_of = _contracts
ids_of = _ids


# --- quotas and rotation -----------------------------------------------------

def _priority(query: Query, stats: dict[str, dict], now: datetime) -> float:
    """A query's urgency: the hours since its last run, times what it gets
    through the gate on each run (plus one, so that a barren query still ends
    up running). Never run: infinite."""
    line = stats.get(query.key)
    if not line or not line.get("runs"):
        return math.inf
    last = datetime.fromisoformat(line["last_run_at"])
    hours = max((now - last).total_seconds() / 3600, 0.0)
    return hours * (1 + line["passed"] / line["runs"])


def select(plan: list[Query], stats: dict[str, dict], settings: Settings,
           *, now: datetime | None = None) -> list[Query]:
    """This cycle's queries: per source, at most its quota.

    Each account gets its turn: the slots go one at a time to the account
    served least so far this cycle, which takes its best query. A shared query
    counts for every account asking it. Within an account, the most requested
    first (number of accounts), then the most urgent (`_priority`): a query
    never run comes first, and a query that pays off comes back more often than
    a barren one — "data engineer" in Paris does not wait for "snowflake" in
    Menton's turn. Each cycle thus picks up where the previous one stopped.

    Ranking by the number of accounts alone starved every query asked by a
    single account: from 2026-11-06 to 2026-11-29, the 50 shared JobSpy
    queries filled the quota of 26 at every cycle, and an account alone on its
    zone (a Barcelona search, say) never reached LinkedIn or Indeed.
    """
    now = now or datetime.now(timezone.utc)
    by_source: dict[str, list[Query]] = {}
    for q in plan:
        by_source.setdefault(q.source, []).append(q)
    chosen = []
    for source, source_queries in by_source.items():
        source_queries.sort(key=lambda q: (-len(q.users), -_priority(q, stats, now),
                                     q.key))
        chosen += _fair_share(source_queries, settings.quota(source))
    return chosen


def _fair_share(ranked: list[Query], quota: int) -> list[Query]:
    """At most `quota` of the `ranked` queries, the slots handed out in turn
    to the account served least so far (ties: the lowest id)."""
    def askers(q: Query):
        return q.users or frozenset({-1})

    served: Counter = Counter()
    remaining = list(ranked)
    picked: list[Query] = []
    while remaining and len(picked) < quota:
        waiting = {u for q in remaining for u in askers(q)}
        turn = min(waiting, key=lambda u: (served[u], u))
        query = next(q for q in remaining if turn in askers(q))
        remaining.remove(query)
        picked.append(query)
        for u in askers(query):
            served[u] += 1
    return picked


def coverage_cycles(plan: list[Query], settings: Settings) -> dict[str, int]:
    """Per source, the number of cycles needed to run everything."""
    account = Counter(q.source for q in plan)
    return {s: math.ceil(n / max(settings.quota(s), 1)) for s, n in account.items()}


def board_terms(wishes: list[Wish], limit: int) -> list[str]:
    """The terms passed to the boards that search by keyword: the first term of
    each job, the most requested first, at equal rank in the expectations'
    order."""
    rank: dict[str, tuple[int, int]] = {}
    term_list: dict[str, str] = {}
    for w in wishes:
        for i, term_text in enumerate(w.primary):
            folded = fold(term_text)
            n, first = rank.get(folded, (0, i))
            rank[folded] = (n + 1, min(first, i))
            term_list.setdefault(folded, term_text)
    order = sorted(rank, key=lambda c: (-rank[c][0], rank[c][1]))
    return [term_list[c] for c in order[:limit]]


def board_wanted(theme: str, tier: str, wishes: list[Wish]) -> bool:
    """Is a catalogue board read? Yes if it is tier S or A, or of the data or
    prestige theme (shared); a music or football board, if at least one account
    has that passion. No account: no."""
    if not wishes:
        return False
    theme_sectors = _PASSION_THEMES.get(theme)
    if theme_sectors is None or (tier or "C").upper() in ("S", "A"):
        return True
    return any(w.sectors & theme_sectors for w in wishes)


# --- the run history ---------------------------------------------------------

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def record_runs(db, queries: list[Query], fetched: Counter) -> None:
    """One run of each query, and what it fetched."""
    at = _now()
    with db._conn() as conn:
        for q in queries:
            n = fetched.get(q.key, 0)
            conn.execute(
                """INSERT INTO search_plan_runs
                       (key, source, term, place, last_run_at, runs,
                        fetched, last_fetched, users)
                   VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
                   ON CONFLICT(key) DO UPDATE SET
                       last_run_at = excluded.last_run_at,
                       runs = runs + 1,
                       fetched = fetched + excluded.fetched,
                       last_fetched = excluded.last_fetched,
                       users = excluded.users""",
                (q.key, q.source, q.term, q.where, at, n, n, len(q.users)))


def record_outcomes(db, new: Counter, passed: Counter) -> None:
    """What each query's offers became: new in the database, then through the
    pre-LLM gate (so annotated)."""
    with db._conn() as conn:
        for key in set(new) | set(passed):
            conn.execute(
                "UPDATE search_plan_runs SET new = new + ?, passed = passed + ?"
                " WHERE key = ?", (new.get(key, 0), passed.get(key, 0), key))


def run_stats(db) -> dict[str, dict]:
    with db._conn() as conn:
        return {r["key"]: dict(r) for r in conn.execute(
            "SELECT * FROM search_plan_runs")}


# --- the preview estimate ----------------------------------------------------

def annotation_unit_cost(db, prices: dict[str, float]) -> float:
    """The average cost of an annotation: that of the last month, if there were
    enough annotations to measure it, otherwise `ANNOTATION_TOKENS` at the
    scoring model's price."""
    since = (datetime.now(timezone.utc)
              - timedelta(days=_UNIT_COST_WINDOW_DAYS)).isoformat()
    with db._conn() as conn:
        cost = conn.execute(
            "SELECT coalesce(sum(cost_eur), 0) FROM llm_usage"
            " WHERE purpose = 'annotate' AND at >= ?", (since,)).fetchone()[0]
        n = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE role_family IS NOT NULL"
            " AND first_seen >= ?", (since,)).fetchone()[0]
    if n >= _UNIT_COST_MIN_SAMPLES and cost > 0:
        return cost / n
    entry, exit = ANNOTATION_TOKENS
    return (entry * prices.get("input", 0) + exit * prices.get("output", 0)) / 1e6


def estimate(plan: list[Query], user_id: int, settings: Settings,
             stats: dict[str, dict], unit_cost_eur: float) -> dict:
    """What an account's queries cost per month.

    Per query: runs per month (its source's quota over the size of that
    source's plan), times the offers it gets through the gate on each run (its
    history, otherwise its source's, otherwise `DEFAULT_PASSED_PER_RUN`),
    divided by its requesters — a shared offer is paid by several.
    """
    mine = [q for q in plan if user_id in q.users]
    by_source = Counter(q.source for q in plan)
    mean: dict[str, float] = {}
    for source in by_source:
        lines = [s for s in stats.values() if s["source"] == source and s["runs"]]
        runs = sum(s["runs"] for s in lines)
        if runs:
            mean[source] = sum(s["passed"] for s in lines) / runs
    expected_jobs = 0.0
    for q in mine:
        pace = CYCLES_PER_MONTH * min(1.0, settings.quota(q.source)
                                        / by_source[q.source])
        line = stats.get(q.key)
        if line and line["runs"]:
            par_run = line["passed"] / line["runs"]
        else:
            par_run = mean.get(q.source, DEFAULT_PASSED_PER_RUN)
        expected_jobs += pace * par_run / len(q.users)
    return {
        "queries": len(mine),
        "shared": sum(1 for q in mine if len(q.users) > 1),
        "offers_month": round(expected_jobs),
        "cost_eur_month": round(expected_jobs * unit_cost_eur, 2),
    }


# --- who drives collection ---------------------------------------------------

def wishes(db, *, multi_user: bool) -> tuple[list[Wish], list[Wish]]:
    """(wishes driving the queries, wishes of every served account).

    The served accounts are the active ones that saved their preferences
    (`user_prefs.served`), or account no. 1 alone as long as
    `multi_user_scoring` is down: only it then gets scores. Those driving the
    queries are those that can still spend; the catalogue boards, which cost no
    token before the gate, follow every served account (`board_wanted`).
    """
    # Late imports: `personal_scoring` imports this module.
    from src import budget
    from src.personal_scoring import load_scoring_prefs
    from src.users import OWNER_USER_ID, UserRepository

    repo = UserRepository(db)
    from src import user_prefs
    accounts = user_prefs.served(db, repo.list_active()) if multi_user else [
        u for u in [repo.get(OWNER_USER_ID)] if u is not None and u.is_active]
    served, drivers = [], []
    for user in accounts:
        user_wish = wish_of(user.id, load_scoring_prefs(db, user.id))
        served.append(user_wish)
        if budget.can_spend(db, user):
            drivers.append(user_wish)
    return drivers, served


def collect_preview(db, user, sp, settings: Settings) -> dict:
    """What expectations not saved yet would ask of collection, and what it
    would cost this account per month.

    The plan is that of every account driving collection (the multi-user path,
    that of batch 6's switch), this account taken with the form's expectations.
    Nothing is written.
    """
    from src import budget

    drivers, _ = wishes(db, multi_user=True)
    me = wish_of(user.id, sp)
    plan = build_plan([w for w in drivers if w.user_id != user.id] + [me],
                      settings)
    result = estimate(plan, user.id, settings, run_stats(db),
                        annotation_unit_cost(db, settings.prices))
    state = budget.status(db, user)
    result.update(
        budget_eur_month=round(state.budget_eur, 2), exempt=state.exempt,
        # Chosen but not collected yet: the page says so.
        countries_pending=[c for c in sp.countries if c not in COLLECT_COUNTRIES])
    return result


def summary(db, settings: Settings, *, multi_user: bool, limit: int = 300) -> dict:
    """The plan as the admin sees it: per source, its queries, its quota and
    the number of cycles to run everything; per query, its requesters, whether
    it goes out at the next cycle, and what it brought. A query that fetches a
    lot and gets nothing through the gate is a signal to touch up the taxonomy:
    they come first."""
    drivers, served = wishes(db, multi_user=multi_user)
    plan = build_plan(drivers, settings)
    stats = run_stats(db)
    upcoming = {q.key for q in select(plan, stats, settings)}
    cycles = coverage_cycles(plan, settings)
    account = Counter(q.source for q in plan)
    lines = []
    for q in plan:
        line = stats.get(q.key) or {}
        lines.append({
            "source": q.source, "term": q.term, "where": q.where,
            "users": len(q.users), "next": q.key in upcoming,
            "last_run_at": line.get("last_run_at"),
            "runs": line.get("runs", 0), "fetched": line.get("fetched", 0),
            "new": line.get("new", 0), "passed": line.get("passed", 0),
        })
    lines.sort(key=lambda r: (-(r["fetched"] - r["passed"]), r["source"], r["term"]))
    return {
        "accounts": len(drivers),
        "capped": sorted({w.user_id for w in served} - {w.user_id for w in drivers}),
        "board_terms": board_terms(served, settings.board_terms),
        "total": len(plan),
        "sources": [{"source": s, "queries": n, "quota": settings.quota(s),
                     "cycles": cycles[s]} for s, n in sorted(account.items())],
        "queries": lines[:limit],
    }
