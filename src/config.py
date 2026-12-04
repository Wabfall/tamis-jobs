import os
import re
from dataclasses import dataclass, field

import yaml

from src import taxonomy


@dataclass
class TelegramConfig:
    token: str
    # Deprecated: only bootstraps account no. 1 (see
    # src/telegram_link.py:seed_owner_chat_id). Every account then links itself
    # from /preferences, and the bot no longer compares anything with this
    # value.
    chat_id: str = ""


@dataclass
class PreferenceConfig:
    """The scales of the declared preferences.

    Grouped rather than added one by one to the scorer's signature: `rescore`
    and `apply_score` have 33 call sites in the tests, and widening them for
    each new setting makes the signature unreadable. A missing scale is an
    empty dictionary, so the matching rule returns 0.
    """
    region_bonus: dict[str, int] = field(default_factory=dict)
    city_bonus: dict[str, int] = field(default_factory=dict)
    title_penalty: dict[str, int] = field(default_factory=dict)
    paris_tier_ladder: dict[str, int] = field(default_factory=dict)
    # Points removed by job family, as judged by the model. Measured on
    # 2026-09-20: non-data families are 30 % of the open stock, 30 ratings out
    # of 32 at 1-2, one application out of 32 — and 13 of the 33 offers above
    # the alert threshold.
    role_penalty: dict[str, int] = field(default_factory=dict)
    # Points removed by the years required. Two named steps rather than a
    # single threshold: "senior at three or four years is fine, at ten the gap
    # is too big".
    years_required_penalty: dict[str, int] = field(default_factory=dict)
    # The declared years of experience, which make `years_required_penalty`
    # and the "Senior" title relative to the person. 0 = unknown: only the
    # absolute steps apply (the config path, account no. 1's legacy scorer).
    years_experience: int = 0
    # Points removed by days on site. Keys are integers from 0 to 5; a missing
    # key is worth zero, so 0, 1 and 2 days cost nothing.
    onsite_days_penalty: dict[int, int] = field(default_factory=dict)
    # The score raised to this value for a western France offer, at an S or A
    # employer, on a data family job. Zero turns the rule off. See
    # `preferences.grand_ouest_ceiling` for the reason of the family condition.
    grand_ouest_ceiling: int = 0
    # The user's zones (`src/places.py`), which replace `region_bonus` and
    # `city_bonus` when set. None: the `config.yml` path, which keeps both
    # scales. `remote_bonus` goes to an offer naming no place, like
    # `region_bonus["remote"]`.
    zones: list[dict] | None = None
    remote_bonus: int = 0
    # The target levels (`config/taxonomy.yaml › levels`) and the penalty of an
    # offer at another level; empty, no rule. The liked companies: name ->
    # points added to the score. Neither exists in `config.yml`: they are
    # account criteria (batch 6 of expectations).
    levels: list[str] = field(default_factory=list)
    level_penalty: int = 0
    companies_liked: dict[str, int] = field(default_factory=dict)


@dataclass
class SearchConfig:
    alert_threshold: int
    digest_threshold: int
    digest_size: int
    max_age_days: int
    countries: list[str]
    weights: dict[str, int]
    data_signals: list[str]
    role_signals: list[str]
    titles_exclude: list[str]
    company_blacklist: list[str]
    # Words that only count as a role alongside a data word. They never grant
    # the engineering exception by theme.
    weak_role_signals: list[str] = field(default_factory=list)
    # Themes where a specialised engineering title is enough, without a data
    # word. These employers rarely name a job "data engineer", and it is
    # precisely there that a year counts for what comes next.
    engineering_only_themes: tuple[str, ...] = ("music", "football", "prestige")
    # The passion axis of the historical scoring prompt (account no. 1 before
    # it saves its own expectations): what "passion" means, and the sectors
    # its prefill gives importance 5. Empty: the profile's interests.
    passion_axis: str = ""
    passion_sectors: tuple[str, ...] = ()
    # Points removed by the seniority gap as judged by the model.
    seniority_penalty: dict[str, int] = field(
        default_factory=lambda: {"under": 8, "match": 0, "over": 20}
    )
    # Points added by the employer's CV rating. A bonus rather than an axis:
    # `tier` is a category kept by hand, not a continuous rating, and putting
    # it in `growth` would correct the model's judgement with ours without
    # either staying readable.
    tier_bonus: dict[str, int] = field(
        default_factory=lambda: {"S": 8, "A": 4, "B": 0, "C": 0}
    )
    # Size of `/top`, distinct from the digest's: the digest is what comes to
    # you every morning, `/top` is what you go and fetch when you have time to
    # apply. Capping them together at 5 hid the stock.
    top_size: int = 15
    # What makes a mission acceptable: a floor rate and duration, and the
    # points removed when it goes below them — or when the rate is not
    # published, because a mission without a rate must not lead the ranking
    # blindly.
    mission_terms: dict[str, int] = field(default_factory=lambda: {
        "min_tjm": 400, "min_months": 8,
        "low_tjm_penalty": 15, "short_penalty": 15, "unknown_tjm_penalty": 6,
        # The mirror of the penalties: a mission that holds its floors gains
        # points, otherwise nothing told it from a mission that is merely not
        # bad. Measured on 2026-09-18: the 78 missions at a day rate >= 400 and
        # >= 8 months topped out at 68 and never reached the digest.
        "on_terms_bonus": 12,
    })
    # Points removed by work mode. Unknown costs nothing: most LinkedIn ads do
    # not say.
    work_mode_penalty: dict[str, int] = field(
        default_factory=lambda: {"onsite": 12, "hybrid": 0, "remote": 0}
    )
    # Maximum age of an aggregator offer offered by /top, the digest and
    # /search. An ATS board proves an offer is open by returning it; LinkedIn
    # and the like prove nothing, so age decides.
    listing_max_days: int = 14
    # The declared preferences: region, title banality, Paris scale. See
    # PreferenceConfig.
    preferences: "PreferenceConfig" = field(default_factory=lambda: PreferenceConfig())
    # Names of IT consultancies, consulting firms, umbrella and recruitment
    # companies. An offer from these employers is set aside for a permanent
    # job, never for freelance.
    esn: list[str] = field(default_factory=list)
    multi_user_scoring: bool = False


@dataclass
class Employer:
    """An employer that matters and that no board of `companies` covers."""
    name: str
    tier: str
    aliases: list[str] = field(default_factory=list)


@dataclass
class LLMConfig:
    scoring_model: str
    application_model: str
    # Euros per million tokens, per slug. Two tables and not two numbers: the
    # two models do not have the same price. A missing slug costs 0 on the
    # counter, and `LLMClient` reports it in the log. Covers every call billed
    # in `llm_usage` (score_job, mail, letters).
    price_per_mtok_in: dict[str, float] = field(default_factory=dict)
    price_per_mtok_out: dict[str, float] = field(default_factory=dict)
    # The price of the scoring model alone, in euros per million tokens. It
    # serves to count what the multi-user pipeline's annotation and refining
    # cost in `llm_usage`, and so to stop refining at each user's cap. Kept by
    # hand like the exchange rates: OpenRouter publishes its prices in dollars,
    # and copying them as is overestimates spending by a few percent, which is
    # the right direction of error for a budget.
    scoring_price_eur_per_mtok: dict[str, float] = field(
        default_factory=lambda: {"input": 0.09, "output": 0.55}
    )


@dataclass
class CityCost:
    rent: int
    living: int
    tax_rate: float
    # 1 = finding housing is simple, 5 = jungle. Distinct from rent: measures
    # the hardship (shortage, opacity, scams), not the price.
    housing_difficulty: int = 3
    housing_note: str = ""


@dataclass
class FinanceConfig:
    current_net_monthly: int
    baseline_city: str
    cities: dict[str, CityCost]
    currency_to_eur: dict[str, float] = field(default_factory=lambda: {"EUR": 1.0})
    # Days really billed in a mission year: 218 working days minus the time
    # between contracts and the holidays a freelancer pays for themselves. 200
    # is cautious on purpose — overestimating this number puts a mediocre
    # mission ahead of a decent permanent job, which is the costly mistake.
    freelance_billable_days: int = 200
    # Share of turnover going to contributions, taxes and overheads. It is what
    # makes a day rate comparable to a salary: without it, 500 EUR/day would
    # read as 100,000 EUR net.
    freelance_charge_rate: float = 0.45
    # Future residence city chosen for full remote. Unknown by default.
    remote_residence_city: str | None = None


@dataclass
class RSSConfig:
    enabled: bool
    feeds: list[str]


@dataclass
class AmazonConfig:
    enabled: bool = False
    # ISO alpha-3: it is the only country filter the API really applies. A
    # list, not a country: Amazon hires in Barcelona and Madrid as much as in
    # Paris, and a single `country` made those offices invisible.
    countries: list[str] = field(default_factory=lambda: ["FRA"])


@dataclass
class AdzunaConfig:
    """The aggregator with a documented API (GB, DE, NL, IT, ES, BE).
    Requires ADZUNA_APP_ID and ADZUNA_APP_KEY; skipped with a warning without
    them."""
    enabled: bool = False
    # The free key allows 250 calls a day: 10 queries x 2 pages x 4 cycles.
    max_queries_per_cycle: int = 10
    max_pages: int = 2
    max_days_old: int = 7


@dataclass
class InfoJobsConfig:
    """Spain's first generalist board, official API. Requires
    INFOJOBS_CLIENT_ID and INFOJOBS_CLIENT_SECRET; skipped with a warning
    without them."""
    enabled: bool = False
    max_queries_per_cycle: int = 15
    max_pages: int = 2


@dataclass
class FranceTravailConfig:
    """Exhaustive on France, but it waits for two OAuth secrets.

    `enabled: true` without credentials must not prevent startup: the source is
    built, fails on its first cycle, and says so in the health report.
    """
    enabled: bool = False
    max_queries_per_cycle: int = 20
    # The API caps a page at 150 offers. Without pagination, "exhaustive on
    # France" meant "the first 150 by relevance", and an ad published yesterday
    # could stay invisible behind older, better ranked ones. Four pages cover
    # 600 offers per keyword.
    max_pages: int = 4


@dataclass
class MailConfig:
    """Tracking through the Gmail mailbox.

    The secrets are not here: they live in the environment, and their absence
    is enough to turn the task off. What is here is what can be set without
    rebuilding the image.
    """
    # The platforms' senders. A relevant email from a domain missing from this
    # list, and which does not name the company, will be missed: that is the
    # accepted price of a narrow query. Unmatched emails are recorded with
    # their sender, precisely so that one sees what is missing here.
    senders: list[str] = field(default_factory=lambda: [
        "welcometothejungle.com", "free-work.com", "hellowork.com",
        "linkedin.com", "indeed.com", "apec.fr",
    ])
    # The reading pace: the interval of the `mail_sync` task. It is read at
    # startup, so changing it requires a restart.
    sync_hours: int = 1
    # Window on first start, and after a database restarted from scratch.
    catchup_days: int = 3
    # Emails loaded per cycle. The rest waits for the next cycle: the window
    # only moves forward on what was really read.
    batch_size: int = 50

    def __post_init__(self):
        # A string goes through `**` silently, and `build_query` iterates over
        # what it is given: `senders: free-work.com` becomes `from:f OR from:r
        # OR from:e OR ...`, that is a good part of private mail. This query is
        # the batch's only safeguard — the `gmail.readonly` scope covers the
        # whole mailbox — so a startup that refuses beats a cycle that obeys a
        # typo.
        if not isinstance(self.senders, list):
            raise ValueError(
                "mail.senders must be a list of domains, not "
                f"{type(self.senders).__name__}: a single value would be read "
                "letter by letter and open the whole mailbox"
            )
        # Converted like the rest of the file: `catchup_days: "3"` would load
        # silently and only fail weeks later, in the catch-up's `timedelta`, at
        # the very moment the window was meant to save the day. Zero and
        # negative values are refused likewise: `batch_size: 0` freezes
        # tracking forever — one query an hour, no email read, a window that no
        # longer moves, and `/suivi` simply looking quiet.
        for key in ("sync_hours", "catchup_days", "batch_size"):
            raw = getattr(self, key)
            try:
                value = int(raw)
            except (TypeError, ValueError):
                value = None
            if value is None or value <= 0:
                raise ValueError(
                    f"mail.{key} must be a positive integer, not {raw!r}"
                )
            setattr(self, key, value)


@dataclass
class HtmlSite:
    """A careers page read with a regex. A last resort, and it looks like one.

    Reserved for employers that have no ATS at all. The pattern must provide
    two named groups, `title` and `url`; anything more complex calls for a real
    adapter.
    """
    company: str
    url: str
    pattern: str
    theme: str = "data"
    location: str = ""
    country: str | None = None
    snippet_pattern: str = ""
    tier: str = "C"


@dataclass
class CompanyRef:
    ats: str
    board: str
    theme: str
    # The employer's rating on the CV axis. It only plays on a salaried job: on
    # a freelance mission one does not put the intermediary on one's CV, one
    # puts the mission. "C" (neutral) by default, so that an entry without a
    # rating is never advantaged by its silence.
    tier: str = "C"
    # Workday is not addressed by a single slug but by a triple. `board` stays
    # filled in (it is the tenant) so that /market keeps naming the source like
    # the others.
    tenant: str = ""
    site: str = ""
    dc: str = "wd1"
    # Eightfold is addressed by a host and a domain, not by a slug. Phenom by a
    # host and a language path.
    host: str = ""
    domain: str = ""
    path: str = ""
    # SuccessFactors requires a locale: without it, HTTP 400.
    locale: str = ""
    # Workday only: ISO2 countries a global tenant is searched in (its
    # `locationCountry` facet). Empty: the whole world, as before.
    countries: list[str] = field(default_factory=list)
    # Names under which the employer publishes elsewhere, when its slug does
    # not guess them: `psg` does not look like "Paris Saint-Germain".
    names: list[str] = field(default_factory=list)


@dataclass
class Config:
    telegram: TelegramConfig
    search: SearchConfig
    llm: LLMConfig
    finance: FinanceConfig
    rss: RSSConfig
    companies: list[CompanyRef] = field(default_factory=list)
    amazon: AmazonConfig = field(default_factory=AmazonConfig)
    francetravail: FranceTravailConfig = field(default_factory=FranceTravailConfig)
    adzuna: AdzunaConfig = field(default_factory=AdzunaConfig)
    infojobs: InfoJobsConfig = field(default_factory=InfoJobsConfig)
    html_sites: list[HtmlSite] = field(default_factory=list)
    employers: list[Employer] = field(default_factory=list)
    mail: MailConfig = field(default_factory=MailConfig)
    # Terms passed every cycle to the boards that search by keyword (Workday,
    # Phenom, Eightfold, SuccessFactors, Amazon): the most requested of the
    # plan (`search_plan.board_terms`).
    board_search_terms: int = 2
    # Which access tiers may collect (`src.sources.base.ACCESS_TIERS`). All
    # three by default, so a self-hosted instance keeps every source it
    # enables; a hosted service sets `[official]`.
    allowed_tiers: tuple[str, ...] = ("official", "career_site", "scraping")
    # Extensions this instance cannot run without (`extensions.required`): a
    # start without one of them stops, instead of collecting without its
    # sources and saying nothing.
    required_extensions: tuple[str, ...] = ()
    # The `sources:` section as written, for the extensions that read their
    # own settings from it (`sources.jobspy`, `sources.wttj`...): the core
    # only parses the sources it owns.
    source_settings: dict = field(default_factory=dict)


def _expand(val):
    """Replace ${VAR} with os.environ[VAR]."""
    if not isinstance(val, str):
        return val

    def _replace(m):
        name = m.group(1)
        try:
            return os.environ[name]
        except KeyError:
            raise ValueError(
                f"Environment variable '{name}' required by config but not set"
            ) from None

    return re.sub(r"\$\{(\w+)\}", _replace, val)


def _expand_optional(val) -> str:
    """Like `_expand`, but a missing variable returns "" instead of raising.

    Reserved for deprecated settings kept for the transition: requiring them
    would fail a deployment that no longer needs them.
    """
    if val is None:
        return ""
    try:
        return _expand(val)
    except ValueError:
        return ""


def _allowed_tiers(raw) -> tuple[str, ...]:
    """`sources.allowed_tiers`, checked: a misspelt tier would otherwise
    silently switch every source of that tier off."""
    from src.sources.base import ACCESS_TIERS

    if raw is None:
        return ACCESS_TIERS
    if isinstance(raw, str):
        raw = [raw]
    tiers = tuple(str(tier).strip().lower() for tier in raw)
    unknown = [tier for tier in tiers if tier not in ACCESS_TIERS]
    if unknown:
        raise ValueError(
            f"sources.allowed_tiers: unknown tier(s) {unknown}, "
            f"expected among {list(ACCESS_TIERS)}"
        )
    if not tiers:
        raise ValueError("sources.allowed_tiers is empty: nothing would collect")
    return tiers


def load_config(path: str = "config.yml") -> Config:
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    tg = raw["telegram"]
    s = raw["search"]
    llm = raw["llm"]
    end = raw["finance"]
    src = raw.get("sources", {})
    rss = src.get("rss", {})

    companies = [
        CompanyRef(
            ats=entry["ats"],
            # A Workday entry names its tenant rather than a board: without
            # this fallback, it would arrive with an empty board and /market
            # would not know which company it is about.
            board=entry.get("board") or entry.get("tenant", ""),
            theme=theme,
            tier=entry.get("tier", "C"),
            tenant=entry.get("tenant", ""),
            site=entry.get("site", ""),
            dc=entry.get("dc", "wd1"),
            host=entry.get("host", ""),
            domain=entry.get("domain", ""),
            path=entry.get("path", ""),
            locale=entry.get("locale", ""),
            countries=[str(c).upper() for c in entry.get("countries", [])],
            names=list(entry.get("names", [])),
        )
        for theme, entries in raw.get("companies", {}).items()
        for entry in entries
    ]

    return Config(
        telegram=TelegramConfig(
            token=_expand(tg["token"]),
            chat_id=_expand_optional(tg.get("chat_id")),
        ),
        search=SearchConfig(
            alert_threshold=s["alert_threshold"],
            digest_threshold=s["digest_threshold"],
            digest_size=s.get("digest_size", 5),
            max_age_days=s.get("max_age_days", 45),
            countries=[c.upper() for c in s["countries"]],
            weights=s["weights"],
            seniority_penalty=s.get(
                "seniority_penalty", {"under": 8, "match": 0, "over": 20}
            ),
            data_signals=[t.lower() for t in s["data_signals"]],
            role_signals=[t.lower() for t in s["role_signals"]],
            weak_role_signals=[t.lower() for t in s.get("weak_role_signals", [])],
            titles_exclude=[t.lower() for t in s["titles_exclude"]],
            company_blacklist=[c.lower() for c in s.get("company_blacklist", [])],
            engineering_only_themes=tuple(
                s.get("engineering_only_themes", ["music", "football", "prestige"])
            ),
            passion_axis=str((s.get("passion_axis") or {}).get("text") or ""),
            passion_sectors=tuple(str(code) for code in
                                  ((s.get("passion_axis") or {}).get("sectors") or ())),
            tier_bonus=s.get("tier_bonus", {"S": 8, "A": 4, "B": 0, "C": 0}),
            top_size=s.get("top_size", 15),
            mission_terms={
                **SearchConfig.__dataclass_fields__["mission_terms"].default_factory(),
                **s.get("mission_terms", {}),
            },
            work_mode_penalty={
                **SearchConfig.__dataclass_fields__["work_mode_penalty"].default_factory(),
                **s.get("work_mode_penalty", {}),
            },
            listing_max_days=s.get("listing_max_days", 14),
            preferences=PreferenceConfig(
                region_bonus=s.get("region_bonus", {}),
                city_bonus=s.get("city_bonus", {}),
                title_penalty=s.get("title_penalty", {}),
                paris_tier_ladder=s.get("paris_tier_ladder", {}),
                # Completed for the families added to the taxonomy: each takes
                # the penalty of its original family, and no score moves when
                # the taxonomy grows.
                role_penalty=taxonomy.expand_role_penalty(
                    s.get("role_penalty", {})),
                years_required_penalty=s.get("years_required_penalty", {}),
                onsite_days_penalty={
                    int(days): points
                    for days, points in s.get("onsite_days_penalty", {}).items()
                },
                grand_ouest_ceiling=s.get("grand_ouest_ceiling", 0),
            ),
            esn=[e.lower() for e in s.get("esn", [])],
            multi_user_scoring=bool(s.get("multi_user_scoring", False)),
        ),
        llm=LLMConfig(
            scoring_model=llm["scoring_model"],
            application_model=llm["application_model"],
            # `or {}`: a key present but empty is None in YAML.
            price_per_mtok_in={
                str(slug): float(price)
                for slug, price in (llm.get("price_per_mtok_in") or {}).items()
            },
            price_per_mtok_out={
                str(slug): float(price)
                for slug, price in (llm.get("price_per_mtok_out") or {}).items()
            },
            scoring_price_eur_per_mtok={
                **LLMConfig.__dataclass_fields__[
                    "scoring_price_eur_per_mtok"].default_factory(),
                **{model_name: float(model_price) for model_name, model_price in
                   (llm.get("scoring_price_eur_per_mtok") or {}).items()},
            },
        ),
        finance=FinanceConfig(
            current_net_monthly=end["current_net_monthly"],
            baseline_city=end["baseline_city"],
            remote_residence_city=end.get("remote_residence_city"),
            cities={
                name: CityCost(**values) for name, values in end["cities"].items()
            },
            currency_to_eur={
                code.upper(): float(rate)
                for code, rate in end.get("currency_to_eur", {"EUR": 1.0}).items()
            },
            freelance_billable_days=int(end.get("freelance_billable_days", 200)),
            freelance_charge_rate=float(end.get("freelance_charge_rate", 0.45)),
        ),
        rss=RSSConfig(
            enabled=rss.get("enabled", False),
            feeds=rss.get("feeds", []),
        ),
        amazon=AmazonConfig(**src.get("amazon", {})),
        francetravail=FranceTravailConfig(**src.get("francetravail", {})),
        adzuna=AdzunaConfig(**src.get("adzuna", {})),
        infojobs=InfoJobsConfig(**src.get("infojobs", {})),
        html_sites=[HtmlSite(**entry) for entry in src.get("html_sites", [])],
        companies=companies,
        employers=[
            Employer(name=entry["name"], tier=str(entry.get("tier", "C")).upper(),
                     aliases=list(entry.get("aliases", [])))
            for entry in raw.get("employers", [])
        ],
        # `or {}` and not a mere default: commenting out the four lines under
        # `mail:` to go back to the defaults leaves the key with None as value,
        # and `MailConfig(**None)` took the whole bot down.
        mail=MailConfig(**(raw.get("mail") or {})),
        board_search_terms=int(src.get("board_search_terms", 2)),
        allowed_tiers=_allowed_tiers(src.get("allowed_tiers")),
        source_settings=dict(src),
        required_extensions=tuple(
            str(name) for name in ((raw.get("extensions") or {}).get("required") or ())),
    )
