import asyncio
import dataclasses
import functools
import logging
import os
from collections import Counter
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

import yaml
from openai import AsyncOpenAI
from aiohttp import web

from src import extensions, fidelity
from src import notifier as notifier_module
from src.backfill import catch_up_multi_user
from src.board_discovery import find_alternatives
from src.bot import JobBot
from src.calibration import measure_bias_by_market, run_calibration_pass
from src.config import Config, load_config
from src.database import PURGE_REJECTED_AFTER_DAYS, RETRYABLE_REASONS, Database
from src.dedup import learned_aliases, split_duplicates
from src.desk.api import add_routes as add_board_routes
from src.desk.admin_api import add_routes as add_admin_routes
from src.desk.session_api import add_routes as add_session_routes
from src.desk.preferences_api import PREFERENCES_SAVED
from src.desk.telegram_api import TelegramLinkSettings
from src.desk.telegram_api import add_routes as add_telegram_routes
from src.auth.middleware import auth_middleware
from src.i18n import gettext, user_language
from src.i18n.web import language_middleware
from src.auth.emails import MAILER
from src.auth.pages import RESET_SENDER
from src.auth.pages import add_routes as add_auth_routes
from src.prospect_search import ProspectSearcher
from src.employers import EmployerTiers
from src.esn import is_esn
from src.filters import passes_common_filters, passes_mandatory_filters
from src.llm import LLMClient
from src.mail.accounts import OAuthApp, adopt_environment_token
from src.mail.imap import cipher_from_env
from src.mail.microsoft import MicrosoftApp
from src.mail.gmail import GmailClient
from src.mail.pipeline import MailOutcome, run_mail_cycle
from src.notifier import TelegramNotifier
from src.pause import is_paused
from src import backup, budget, personal_scoring, search_plan, user_prefs
from src.personal_scoring import UserScores, apply_annotation
from src.telegram_link import seed_owner_chat_id
from src.telegram_notify import (CycleChannel, multi_user_enabled,
                                 owner_channel, run_digest,
                                 send_goal_reminders, send_weekly_recaps, send_personal_alerts)
from src.scheduler import build_scheduler
from src.scorer import apply_score, to_eur
from src.source_health import DEAD, RECOVERED, SourceHealth
from src.source_rhythm import SourceRhythm
from src import source_monitor
from src.user_prefs import ensure_owner_preferences
from src.users import OWNER_USER_ID, UserRepository, ensure_owner
from src.sources.amazon import AmazonSource
from src.sources.ashby import AshbySource
from src.sources.avature import AvatureSource
from src.sources.breezy import BreezySource
from src.sources.base import BaseSource, SourceBlocked
from src.sources.eightfold import EightfoldSource
from src.mailer import Mailer
from src.sources.adzuna import AdzunaSource
from src.sources.francetravail import FranceTravailSource
from src.sources.infojobs import InfoJobsSource
from src.sources.greenhouse import GreenhouseSource
from src.sources.html_site import HtmlSiteSource
from src.sources.lever import LeverSource
from src.sources.oracle import OracleRecruitingSource
from src.sources.phenom import PhenomSource
from src.sources.radancy import RadancySource
from src.sources.rss import RSSSource
from src.sources.smartrecruiters import SmartRecruitersSource
from src.sources.talentsoft import TalentsoftSource
from src.sources.recruitee import RecruiteeSource
from src.sources.teamtailor import TeamtailorSource
from src.sources.successfactors import SuccessFactorsSource
from src.sources.workable import WorkableSource
from src.sources.workday import WorkdaySource

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
# httpx logs every request URL at INFO, and a Telegram API URL carries the
# bot token (/bot<token>/getUpdates): keep those lines out of the logs.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

_ATS_CLASSES = {
    "greenhouse": GreenhouseSource,
    "ashby": AshbySource,
    "lever": LeverSource,
    "smartrecruiters": SmartRecruitersSource,
    "workday": WorkdaySource,
    "eightfold": EightfoldSource,
    "phenom": PhenomSource,
    "successfactors": SuccessFactorsSource,
    "teamtailor": TeamtailorSource,
    "workable": WorkableSource,
    "breezy": BreezySource,
    "oracle": OracleRecruitingSource,
    "avature": AvatureSource,
    "radancy": RadancySource,
    "talentsoft": TalentsoftSource,
    "recruitee": RecruiteeSource,
}

_HEALTH: dict[str, dict] = {}


def in_scope_title(search) -> "callable":
    """Cheap title test reusable by a source to spend its request budget well.

    Deliberately looser than passes_mandatory_filters — it only knows the
    title — so a source that ranks with it never drops anything, it just
    looks at the promising postings first.
    """
    def _matches(title: str) -> bool:
        padded = f" {(title or '').lower()} "
        return any(signal in padded for signal in search.data_signals)

    return _matches


def _add(sources: list, tier: str, source: BaseSource, names=None) -> BaseSource:
    """Adds a source, stamping the employer's CV rating on it.

    The rating travels on the source rather than in each constructor: ten ATS
    families would otherwise have had to learn a parameter that does not
    concern them. `run_collect_cycle` then copies it onto each offer. `catalog`
    says it is a catalogue board: the search plan only reads it if an account
    may want it (`search_plan.board_wanted`).
    """
    source.tier = (tier or "C").upper()
    source.catalog = True
    if names:
        # The slug is not a name: Workday's tenant ("cc" for Chanel), Ashby's
        # and Lever's capitalised slug ("Mistral.ai"). The first name
        # config.yml gives wins, so liked-company bonuses match.
        source.display_name = names[0]
    sources.append(source)
    return source


def build_sources(config: Config) -> list[BaseSource]:
    sources: list[BaseSource] = []
    title_filter = in_scope_title(config.search)
    registry = extensions.current(reserved_ats=_ATS_CLASSES)

    for company in config.companies:
        source_class = _ATS_CLASSES.get(company.ats)
        if source_class is None:
            builder = registry.ats.get(company.ats)
            if builder is None:
                logger.error("unknown ats %r for board %s", company.ats, company.board)
                continue
            _add(sources, company.tier, names=company.names,
                 source=builder(company, title_filter))
            continue
        if source_class is SmartRecruitersSource:
            _add(sources, company.tier, names=company.names, source=SmartRecruitersSource(
                company.board, theme=company.theme, title_filter=title_filter
            ))
            continue
        if source_class is SuccessFactorsSource:
            if not company.host:
                logger.error("successfactors entry %s lacks host", company.board)
                continue
            _add(sources, company.tier, names=company.names, source=SuccessFactorsSource(
                host=company.host, board=company.board, theme=company.theme,
                locale=company.locale or "fr_FR",
            ))
            continue
        if source_class in (TeamtailorSource, LeverSource) and company.host:
            _add(sources, company.tier, names=company.names,
                 source=source_class(company.board, theme=company.theme, host=company.host))
            continue
        if source_class is TalentsoftSource:
            if not company.host:
                logger.error("talentsoft entry %s lacks host", company.board)
                continue
            _add(sources, company.tier, names=company.names, source=TalentsoftSource(
                host=company.host, board=company.board, theme=company.theme))
            continue
        if source_class is AvatureSource or source_class is RadancySource:
            if not company.host:
                logger.error("%s entry %s lacks host", company.ats, company.board)
                continue
            if source_class is AvatureSource:
                source = AvatureSource(host=company.host, path=company.path or "fr_FR/careers",
                                       board=company.board, theme=company.theme)
            else:
                source = RadancySource(host=company.host, path=company.path or "en",
                                       board=company.board, theme=company.theme)
            _add(sources, company.tier, names=company.names, source=source)
            continue
        if source_class is OracleRecruitingSource:
            if not company.host or not company.site:
                logger.error("oracle entry %s lacks host or site", company.board)
                continue
            _add(sources, company.tier, names=company.names, source=OracleRecruitingSource(
                host=company.host, site=company.site, board=company.board,
                theme=company.theme, title_filter=title_filter,
            ))
            continue
        if source_class is PhenomSource:
            if not company.host or not company.path:
                logger.error("phenom entry %s lacks host or path", company.board)
                continue
            _add(sources, company.tier, names=company.names, source=PhenomSource(
                host=company.host, path=company.path, board=company.board,
                theme=company.theme,
            ))
            continue
        if source_class is EightfoldSource:
            if not company.host or not company.domain:
                logger.error(
                    "eightfold entry %s lacks host or domain", company.board
                )
                continue
            _add(sources, company.tier, names=company.names, source=EightfoldSource(
                host=company.host, domain=company.domain, board=company.board,
                theme=company.theme, title_filter=title_filter,
            ))
            continue
        if source_class is WorkdaySource:
            if not company.tenant or not company.site:
                logger.error(
                    "workday entry %s lacks tenant or site", company.board
                )
                continue
            _add(sources, company.tier, names=company.names, source=WorkdaySource(
                tenant=company.tenant, site=company.site, dc=company.dc,
                theme=company.theme, title_filter=title_filter,
                countries=company.countries,
            ))
            continue
        _add(sources, company.tier, names=company.names,
             source=source_class(company.board, theme=company.theme))

    if config.rss.enabled:
        sources.extend(RSSSource(url) for url in config.rss.feeds)


    for site in config.html_sites:
        _add(sources, site.tier, HtmlSiteSource(
            company=site.company, url=site.url, pattern=site.pattern,
            theme=site.theme, location=site.location, country=site.country,
            snippet_pattern=site.snippet_pattern,
        ))

    if config.amazon.enabled:
        sources.append(AmazonSource(countries=config.amazon.countries))

    if config.francetravail.enabled:
        source = FranceTravailSource(max_pages=config.francetravail.max_pages)
        if source.configured:
            sources.append(source)
        else:
            # Turned on without its two secrets: the deployment must start and
            # say so, neither crash nor pretend it collects.
            logger.warning(
                "francetravail enabled but FRANCE_TRAVAIL_CLIENT_ID / "
                "_SECRET are missing — source ignored"
            )

    # The national APIs (docs/sources-europe.md): same rule as France
    # Travail, a missing key is a warning, never a failed start.
    for section, build, secrets in (
            (config.adzuna, lambda c: AdzunaSource(
                max_pages=c.max_pages, max_days_old=c.max_days_old),
             "ADZUNA_APP_ID / ADZUNA_APP_KEY"),
            (config.infojobs, lambda c: InfoJobsSource(max_pages=c.max_pages),
             "INFOJOBS_CLIENT_ID / INFOJOBS_CLIENT_SECRET")):
        if not section.enabled:
            continue
        source = build(section)
        if source.configured:
            sources.append(source)
        else:
            logger.warning("%s enabled but %s are missing — source ignored",
                           source.name, secrets)

    for factory in registry.source_factories:
        sources.extend(factory(config))

    return allowed_sources(sources, config.allowed_tiers)


def allowed_sources(sources: list[BaseSource], tiers) -> list[BaseSource]:
    """Keeps the sources whose access tier `sources.allowed_tiers` lets run.

    Said once per start, by tier: a hosted instance that drops its career
    sites must be able to tell it from a board that broke.
    """
    for source in sources:
        if not source.access_tier:
            # A source written without a tier would vanish from every cycle
            # with no other trace: say it loudly (tests refuse it too).
            logger.error("source %s declares no access_tier: switched off",
                         getattr(source, "name", type(source).__name__))
    kept = [source for source in sources if source.access_tier in tiers]
    dropped = Counter(source.access_tier or "?" for source in sources
                      if source.access_tier not in tiers)
    for tier, count in sorted(dropped.items()):
        logger.info("sources: %d %s source(s) off (sources.allowed_tiers)", count, tier)
    return kept


def load_profile(path: str = "config/profile.yaml") -> str:
    """Flatten the structured CV into the text block the prompts embed."""
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return yaml.dump(data, allow_unicode=True, sort_keys=False)


# A source that has not answered within this many seconds is abandoned for
# the cycle, and counted as a failure. Ten minutes: the slowest legitimate
# read (an aggregator walking its queries) stays well under; a source can say
# otherwise with a `fetch_timeout` attribute.
SOURCE_TIMEOUT_S = 600
# Stored model failures retried per cycle (`Database.get_stored_failures`):
# four cycles a day drain an outage of a thousand offers in under two days.
RETRY_STORED_PER_CYCLE = 150


def plan_cycle(sources, db, settings: "search_plan.Settings",
               multi_user: bool) -> list[BaseSource]:
    """Hands the search plan out to the sources; returns those to read.

    The driven sources get the queries the quotas let through this cycle, and
    are only read if they have some. The boards that search by keyword get the
    most requested terms. The catalogue boards are only read if a served
    account may want them.
    """
    drivers, served = search_plan.wishes(db, multi_user=multi_user)
    active = {source_name for source in sources for source_name in source.plan_sources}
    plan_settings = dataclasses.replace(settings, quotas={
        source_name: quota for source_name, quota in settings.quotas.items() if source_name in active})
    plan = search_plan.build_plan(drivers, plan_settings)
    chosen = search_plan.select(plan, search_plan.run_stats(db), plan_settings)
    terms = search_plan.board_terms(served, settings.board_terms)
    logger.info("search plan: %d accounts, %d queries, %d this cycle, "
                "coverage in cycles %s", len(drivers), len(plan),
                len(chosen), search_plan.coverage_cycles(plan, plan_settings))

    to_read = []
    for source in sources:
        if source.plan_sources:
            source.use_queries([q for q in chosen
                                if q.source in source.plan_sources])
            if source.queries:
                to_read.append(source)
            continue
        if getattr(source, "catalog", False) and not search_plan.board_wanted(
                getattr(source, "theme", ""), source.tier, served):
            continue
        if source.takes_terms:
            source.use_terms(terms)
        to_read.append(source)
    return to_read


def measured_salary_bias(db, finance) -> dict:
    """The model's salary optimism, measured by market on the ads that
    publish a salary. Shared by the cycle and the startup catch-up, so that
    the stock and the flow estimate salaries the same way."""
    return measure_bias_by_market([
        (estimation, to_eur(published, currency, finance), currency)
        for estimation, published, currency in db.get_salary_observations()
    ])


async def run_startup(db, llm, config, collect) -> None:
    """The first cycle, preceded by the multi-user catch-up when the flag is
    up. Sequential on purpose: both annotate, and one model call at a time is
    the rule of the whole cycle. A failed catch-up does not stop collection.
    """
    if config.search.multi_user_scoring:
        try:
            await catch_up_multi_user(
                db, llm, config.finance, config.search,
                UserRepository(db).list_active(),
                salary_bias=measured_salary_bias(db, config.finance))
        except Exception:
            logger.exception("multi-user catch-up failed at startup")
    await collect()


async def run_collect_cycle(sources, db, notifier, llm, search, finance,
                            health: dict, paused: bool, employer_tiers=None,
                            plan: "search_plan.Settings | None" = None):
    """One cycle: collection, gate, annotation or score, alerts.

    `plan` (the settings of `search_plan.settings_from_config`) drives the
    sources through the search plan; None reads them as they are, like the
    tests that build sources by hand.
    """
    collected = []
    tracker = SourceHealth(db)
    rhythm = SourceRhythm(db)
    now = datetime.now(timezone.utc)
    if plan is not None:
        sources = plan_cycle(sources, db, plan, search.multi_user_scoring)

    for source in sources:
        if not tracker.should_fetch(source.name, now):
            # A dead board, already announced: it is only tested again once a
            # day. Its health row says so, without sending anything.
            health[source.name] = _failure(source.name, "board set aside", health)
            continue
        paced = not getattr(source, "plan_sources", ())
        if paced and not rhythm.should_fetch(source.name, now):
            # A quiet board, read again later (see `source_rhythm`). Its
            # health row stays the last read's.
            logger.debug("%s: quiet, read again later", source.name)
            continue
        try:
            # One hanging source used to hold the whole cycle (audit bug 13).
            jobs = await asyncio.wait_for(
                source.fetch(),
                timeout=getattr(source, "fetch_timeout", SOURCE_TIMEOUT_S))
            logger.info("%s: %d offers", source.name, len(jobs))
            if paced:
                rhythm.record(source.name,
                              sum(1 for job in jobs if not db.exists(job.id)),
                              now)
            # The employer's CV rating comes down from the source onto each
            # offer: it is the only way it reaches the scorer, where it was
            # until then entered by hand for 156 companies and read by nobody.
            display_name = getattr(source, "display_name", None)
            for job in jobs:
                job.tier = getattr(source, "tier", "C")
                if display_name:
                    job.company = display_name
                # An aggregator carries no rating: it is found again by the
                # employer's name, otherwise Deezer via WTTJ stayed "C".
                if employer_tiers is not None:
                    job.tier = employer_tiers.tier_for(job)
            collected.extend(jobs)
            read_at = datetime.now(timezone.utc)
            health[source.name] = {
                "name": source.name, "ok": True, "count": len(jobs), "error": None,
                "last_ok": read_at.strftime("%H:%M"),
                "last_ok_at": read_at.isoformat(),
                "blocked": dict(getattr(source, "blocked", {}) or {}),
            }
            if tracker.success(source.name) == RECOVERED:
                await _report_source_event(notifier, RECOVERED, source.name)
        except SourceBlocked as e:
            # Expected and frequent — visible in health, never a notification.
            logger.warning("%s: blocked — %s", source.name, e)
            health[source.name] = _failure(source.name, str(e), health)
        except Exception as e:
            # `str(e)` is empty for many exceptions (a bare TimeoutError,
            # CancelledError...): the log then read "jobspy: " and said
            # nothing (audit bug 13).
            if isinstance(e, asyncio.TimeoutError):
                error = f"timeout after {getattr(source, 'fetch_timeout', SOURCE_TIMEOUT_S)} s"
            else:
                error = str(e) or repr(e)
            logger.error("%s: %s", source.name, error)
            health[source.name] = _failure(source.name, error, health)
            # No more one message per cycle: a failure is only announced on the
            # cycle where it crosses its threshold, then stays silent until it
            # comes back.
            event = tracker.failure(source.name, error, now)
            if event is not None:
                alternatives = []
                if event == DEAD:
                    alternatives = await find_alternatives(
                        source.name,
                        db.get_company_names(getattr(source, "board", "")),
                    )
                await _report_source_event(notifier, event, source.name,
                                           error, alternatives)
        if plan is not None and source.plan_sources:
            search_plan.record_runs(db, source.ran, Counter(
                job.query for job in collected if job.query))
    # The failures of earlier cycles, retried without waiting for a source to
    # bring them back (see `Database.get_stored_failures`). A slice per cycle,
    # so that an outage's backlog does not land on the model all at once.
    fetched_ids = {job.id for job in collected}
    for job in db.get_stored_failures(limit=RETRY_STORED_PER_CYCLE,
                                      max_age_days=search.max_age_days):
        if job.id not in fetched_ids:
            collected.append(job)

    tracker.save()
    rhythm.save()
    # For the admin page: the last read of each source survives a restart.
    source_monitor.save_cycle(db, health, [source.name for source in sources], now)

    # Account no. 1's examples: this path (`llm.score_job`, the old prompt)
    # stays shared by everyone as long as `multi_user_scoring` is false; the
    # per-user path lives in `src.personal_scoring`.
    liked, disliked = db.get_feedback_examples(limit=10, with_context=True,
                                               user_id=OWNER_USER_ID)

    # Bias measured on the ads that publish a salary: the model estimated them
    # blind, the gap measures its optimism.
    salary_bias = measured_salary_bias(db, finance)
    if salary_bias:
        logger.info("salary bias measured per market: %s", salary_bias)

    # Three-stage scoring. When false, not a line of what follows runs: no
    # annotation, no user_job_scores, no llm_usage.
    multi_user = search.multi_user_scoring
    annotated = []
    # Who wants what, read once per cycle: it is the pre-LLM gate (batch 5 of
    # open expectations), and it decides who pays for an annotation.
    # Only the accounts that saved their preferences: one that never did would
    # want every job (see `user_prefs.served`). The reopen marker follows the
    # same list, so a first save changes it.
    active_users = (user_prefs.served(db, UserRepository(db).list_active())
                    if multi_user else [])
    if multi_user:
        # Before the snapshot, never after: see the function.
        personal_scoring.reopen_gate_if_wishes_changed(db, active_users)
    accounts = (personal_scoring.annotation_accounts(db, active_users)
                if multi_user else [])
    # What each query of the plan brings: new ones, through the gate.
    new, passed = Counter(), Counter()

    # The employer spellings readers' duplicate reports taught: read once,
    # used by both the in-cycle merge and the search across cycles.
    aliases = learned_aliases(db.duplicate_report_companies())
    kept_jobs, also_seen = split_duplicates(collected, aliases)
    for job in kept_jobs:
        if db.exists(job.id):
            if db.get_filter_reason(job.id) not in RETRYABLE_REASONS:
                db.update_last_seen(job.id)
                # The source has just restated the contract's nature, the day
                # rate and the duration: without this line a column added after
                # the first collection kept its default value forever, because
                # `save` inserts with OR IGNORE.
                db.refresh_volatile(job)
                continue
            # A previous cycle could not reach the model, or blew up on this
            # posting. Forget that row so it is processed again instead of
            # being blacklisted by its own id for as long as it stays online.
            db.forget(job.id)

        # The same opening, already read on another board in an earlier
        # cycle: kept once, the twin's freshness renewed. Saved with its
        # reason so that the next cycles skip it at `db.exists`.
        twin = db.find_twin(job, aliases)
        if twin is not None:
            db.update_last_seen(twin)
            db.save(job, filter_reason=f"duplicate:{twin}")
            continue

        if job.query:
            new[job.query] += 1
        try:
            if multi_user:
                # What depends on nobody, then everyone's criteria.
                # Consultancies are judged on config.yml's list of names and on
                # the text, before annotation: `hard_filter` reads it here.
                passes, reason = passes_common_filters(job, search)
                if passes:
                    job.esn = is_esn(job.company, job.description,
                                     getattr(search, "esn", []))
                    takers = personal_scoring.annotation_takers(job, accounts)
                    if not takers:
                        passes = False
                        reason = personal_scoring.gate_reason(job, accounts)
            else:
                passes, reason = passes_mandatory_filters(job, search)
            if not passes:
                db.save(job, filter_reason=reason)
                continue
            if job.query:
                passed[job.query] += 1

            if _awaiting_description(job):
                # The detail did not arrive — capped budget, or a failed call —
                # although this source publishes one. Rating on the title alone
                # would produce an invented score, and `save` being an INSERT
                # OR IGNORE, that score would stay frozen forever: the offer
                # would never be examined again, even once its description is
                # available. The reason is retryable, so the next cycle will
                # take it again — with no model call until then.
                db.save(job, filter_reason="no_description")
                continue

            if budget.global_cap_reached(db):
                # The safety net also stops the historical path: it holds for
                # the whole bill. Retryable reason: the offer will be taken
                # again when the admin raises the cap, or on the 1st.
                db.save(job, filter_reason="budget")
                continue

            if multi_user:
                # Stage 1: the facts, once for all. Stages 2 and 3 come after
                # the loop, on all the cycle's offers.
                payers = [user for user in takers if budget.can_spend(db, user)]
                if not payers:
                    # Those who want it are all at their cap: nobody pays for
                    # them.
                    db.save(job, filter_reason="budget")
                    continue
                if await _annotate(job, db, llm, finance, salary_bias, search,
                                   payers):
                    annotated.append(job)
                continue

            result = await llm.score_job(job, liked=liked, disliked=disliked)
            if result is None:
                db.save(job, filter_reason="llm_failed")
                continue

            apply_score(job, result, finance, search.weights, salary_bias,
                        search.seniority_penalty, search.tier_bonus,
                        search.mission_terms, search.work_mode_penalty,
                        prefs=search.preferences)
            db.save(job, filter_reason=None)
            logger.info("new offer: %s @ %s — %s", job.title, job.company, job.score)

            if job.score >= search.alert_threshold and not paused:
                try:
                    await notifier.send_alert(job)
                    db.mark_alerted(job.id)
                except Exception:
                    logger.exception("alert delivery failed for %s", job.id)
        except Exception:
            # An API error on one posting must not abandon the rest of the batch.
            # It is recorded rather than dropped: an unrecorded failure is
            # re-fetched and re-thrown on every cycle, forever, and shows up
            # nowhere in /stats. `error` is retried like `llm_failed`.
            logger.exception("scoring failed for %s", job.url)
            try:
                db.save(job, filter_reason="error")
            except Exception:
                logger.exception("could not record the failure for %s", job.url)
            continue

    # The same openings on other boards within this cycle: recorded against
    # the offer kept, so the board can say where else it was seen.
    for job in also_seen:
        if db.exists(job.id):
            continue
        twin = db.find_twin(job, aliases)
        if twin is not None:
            db.save(job, filter_reason=f"duplicate:{twin}")

    if plan is not None:
        search_plan.record_outcomes(db, new, passed)

    if multi_user and annotated:
        await _score_for_users(db, llm, finance, annotated)

    # After scoring, which is what consumes. getattr: the cycle's tests build
    # notifiers that only carry what they check.
    notices = getattr(notifier, "send_budget_notices", None)
    if notices is not None:
        try:
            await notices()
        except Exception:
            logger.exception("budget warnings failed on this cycle")


async def _annotate(job, db, llm, finance, salary_bias, search,
                    payers=()) -> bool:
    """Stage 1 on one offer. True if it was annotated and saved.

    The cost is split between `payers` (`budget.charge_annotation`; the common
    pot if there are none) right at the call, successful or not: a call that
    returned nothing was still paid for. A failure is recorded `llm_failed`,
    retried at the next cycle as on the old path.
    """
    annotation, usage = await llm.annotate_job(job)
    budget.charge_annotation(db, usage, list(payers))
    if annotation is None:
        db.save(job, filter_reason="llm_failed")
        return False
    apply_annotation(job, annotation, finance, salary_bias,
                     esn_names=getattr(search, "esn", []))
    db.save(job, filter_reason=None)
    logger.info("new annotated offer: %s @ %s — %s",
                job.title, job.company, job.role_family)
    return True


async def _score_for_users(db, llm, finance, jobs):
    """Stages 2 and 3 for each served user (`score_cycle` skips an account that
    never saved its preferences).

    No alert goes out from here: `send_personal_alerts`, which runs right
    after the cycle, sends each account its own, the owner included. This
    function used to also alert the owner through the cycle's notifier, but
    `CycleChannel.send_alert` is silent once scores are personal: the loop
    then marked the owner's best offers notified without sending them, which
    also took them out of the digest.
    """
    try:
        await personal_scoring.score_cycle(
            db, UserRepository(db).list_active(), jobs, llm, finance)
    except Exception:
        logger.exception("multi-user scoring failed on this cycle")
        return
    UserScores(db).mirror_to_jobs(OWNER_USER_ID, [job.id for job in jobs])


def register_scoring_hooks(app, db, config) -> bool:
    """Plugs stage 2's recomputation into the form's saving.

    The extension point is batch 3's `app[PREFERENCES_SAVED]`: callbacks
    `callback(user_id, prefs)`, sync or async. The recomputation runs in a
    thread because it goes through the whole stock (~1,700 offers) and would
    otherwise block the bot's and Telegram's loop. With the flag down, nothing
    is plugged: the form saves without recomputing anything.
    """
    if not config.search.multi_user_scoring:
        return False
    rescore = functools.partial(personal_scoring.on_preferences_saved,
                                finance=config.finance)
    app[PREFERENCES_SAVED].append(
        lambda user_id, prefs: asyncio.to_thread(rescore, db, user_id))
    return True


# Sources that serve the description in a second, capped call. An ad that comes
# out of it without a description is not an ad without a description: it is a
# call that did not happen, and it will happen at the next cycle.
# SuccessFactors and Phenom are deliberately absent: they never publish full
# text, and the model is warned rather than losing them.
_DESCRIPTION_ON_DEMAND = ("workday", "smartrecruiters", "eightfold")


def _awaiting_description(job) -> bool:
    """True when the description is expected but has not arrived yet."""
    return (
        job.source in _DESCRIPTION_ON_DEMAND
        and job.description_partial
        and not (job.description or "").strip()
    )


async def _report_source_event(notifier, event: str, name: str,
                               error: str = "", alternatives=()):
    try:
        await notifier.send_source_event(event, name, error, list(alternatives))
    except Exception:
        logger.exception("failed to report source event for %s", name)


def _failure(name: str, error: str, health: dict) -> dict:
    previous = health.get(name, {})
    return {
        "name": name, "ok": False, "count": 0, "error": error,
        "last_ok": previous.get("last_ok"),
        "last_ok_at": previous.get("last_ok_at"),
    }


async def send_daily_digest(db, notifier, search, paused: bool):
    if paused:
        logger.info("digest skipped: notifications paused")
        return
    candidates = db.get_digest_candidates(threshold=search.digest_threshold)
    sent = await notifier.send_digest(candidates, limit=search.digest_size)
    # Mark after sending, never before: a Telegram failure must leave the offer
    # in the stock rather than consume it without having shown it.
    db.mark_digested([job.id for job in sent])
    logger.info(
        "digest sent: %d offers out of %d waiting",
        len(sent), len(candidates),
    )
    # The recap of what emails moved on their own. Attached here rather than
    # sent as it happens: one automatic acknowledgement per message would make
    # the bot inaudible, and an inaudible bot ends up muted.
    #
    # Through `_tell` like the others: the digest has already gone and already
    # been marked, raising here would catch up nothing and would end the
    # morning on a traceback.
    #
    # The window is on the handling time, not the receiving time: an email
    # received before the previous recap but handled after it is only told by
    # this one.
    await _tell(notifier.send_mail_recap,
                db.get_email_events_decided_since(hours=24, user_id=OWNER_USER_ID))


async def run_mail_sync_all(db, gmail_app, llm, notifier, users, mail_config):
    """One email tracking cycle per connected mailbox (quarter, project 3).

    Each account reads its own box, with its own window, and is told on its
    own Telegram. A dead token (Google answers 400 or 401) stops that box's
    reading until the account reconnects from "My account", and the account is
    told once — not every hour.
    """
    from src.mail.accounts import GmailAccounts
    from src.notifier import UserChannel

    accounts = GmailAccounts(db, gmail_app)
    for user_id in accounts.connected_ids():
        user = users.get(user_id)
        if user is None or not user.is_active:
            continue
        client = accounts.client_for(user_id)
        if client is None:      # undecryptable: the key changed
            accounts.mark(user_id, error="revoked")
            continue
        if is_paused(db, user_id):
            # Postponed, not read: see run_mail_sync.
            continue
        channel = UserChannel(notifier, user.telegram_chat_id, user_language(user))
        try:
            outcome = await run_mail_sync(db, client, llm, channel, mail_config,
                                          paused=False, user_id=user_id)
        except Exception:
            logger.exception("email tracking failed for account %s", user_id)
            continue
        error = outcome.gmail_error
        if error in (400, 401):
            if accounts.mark(user_id, error="revoked") and user.telegram_chat_id:
                await _tell(channel.send_text, gettext(
                    user_language(user),
                    "📭 Google no longer gives access to your mailbox: "
                    "reconnect it under My account on the board."))
        elif error is not None:
            accounts.mark(user_id, error="unavailable")
        else:
            accounts.mark(user_id, error=None)


async def run_imap_sync_all(db, cipher, llm, notifier, users, mail_config,
                            microsoft_app=None):
    """The same cycle for the mailboxes read through IMAP.

    A refused login stops that box until the account saves a new
    application password, and the account is told once.
    """
    from src.mail.imap import REFUSED, ImapAccounts
    from src.mail.pipeline import IMAP_SYNC_KEY
    from src.notifier import UserChannel

    accounts = ImapAccounts(db, cipher, microsoft_app)
    for user_id in accounts.connected_ids():
        user = users.get(user_id)
        if user is None or not user.is_active or is_paused(db, user_id):
            continue
        client = accounts.client_for(user_id)
        if client is None:      # undecryptable: the key changed
            accounts.mark(user_id, error="revoked")
            continue
        channel = UserChannel(notifier, user.telegram_chat_id, user_language(user))
        try:
            outcome = await run_mail_sync(db, client, llm, channel, mail_config,
                                          paused=False, user_id=user_id,
                                          window=IMAP_SYNC_KEY)
        except Exception:
            logger.exception("IMAP tracking failed for account %s", user_id)
            continue
        error = outcome.gmail_error
        if error == REFUSED:
            if accounts.mark(user_id, error="revoked") and user.telegram_chat_id:
                await _tell(channel.send_text, gettext(
                    user_language(user),
                    "📭 Your mailbox no longer gives access: reconnect it "
                    "under My account on the board."))
        elif error is not None:
            accounts.mark(user_id, error="unavailable")
        else:
            accounts.mark(user_id, error=None)


async def run_mail_sync(db, gmail, llm, notifier, mail_config, paused: bool,
                        *, user_id: int = OWNER_USER_ID, window: str | None = None):
    """One email tracking cycle, and what must be said about it at once.

    The split is the spec's: what calls for an action goes out immediately — an
    interview invitation, a question to settle — and what informs waits for the
    8 a.m. recap.
    """
    if paused:
        # When paused, nothing is read at all — it is a postponement, not a
        # renunciation. Reading without notifying would consume the questions:
        # the email would be recorded with its intent, `_handle` would
        # short-circuit on it at the next cycle, and a proposal can only be
        # answered through the Telegram keyboard, which would never go out. The
        # window does not move, the emails stay at Gmail, and backward
        # pagination catches up on resuming. The same rule as the digest, which
        # returns before marking: the pause defers, it does not throw away.
        logger.info("email tracking: paused, no email read")
        return MailOutcome()

    outcome = await run_mail_cycle(
        db, gmail, llm, senders=mail_config.senders,
        catchup_days=mail_config.catchup_days, limit=mail_config.batch_size,
        user_id=user_id, **({"window": window} if window else {}),
    )
    for entry in outcome.applied:
        if entry["status"] == "interview":
            await _tell(notifier.send_mail_applied, entry)
    for entry in outcome.proposed:
        await _tell(notifier.send_mail_proposal, entry)
    return outcome


async def _tell(send, what):
    """A Telegram failure must not abandon the following messages.

    The status is already set in the database: losing it on display is
    annoying, losing it for the next three emails would be more so. What is
    lost here can still be caught up: the morning recap reminds of interviews,
    and /suivi asks again the questions left unanswered.
    """
    try:
        await send(what)
    except Exception:
        logger.exception("email tracking notification failed")


# The secret `GmailClient` expects, and the environment variable carrying it.
# In a single place: a typo on a name would silently turn tracking off, and
# swapping two values would break it at the first request.
GMAIL_ENV = {
    "client_id": "GMAIL_CLIENT_ID",
    "client_secret": "GMAIL_CLIENT_SECRET",
    "refresh_token": "GMAIL_REFRESH_TOKEN",
}


def build_gmail_client(env) -> GmailClient:
    """The Gmail client as the environment describes it.

    With the three secrets missing, `configured` is false and the task is not
    registered at all: the bot starts without it and nothing else changes.
    """
    return GmailClient(**{arg: env.get(var, "") or ""
                          for arg, var in GMAIL_ENV.items()})


def mail_startup_line(env, sync_hours: int) -> str:
    """What the log says about email tracking at startup.

    Two diagnostic requirements: only name the variables really empty — naming
    all three whatever happens does not say which one is missing — and say
    something on the nominal path. Without this second line, "it works" and
    "the token is revoked" look alike at startup, and the first trace only
    arrives an hour later, as an alert.
    """
    missing = [var for var in GMAIL_ENV.values() if not env.get(var)]
    if missing:
        return ("email tracking off: " + ", ".join(missing)
                + " missing from the environment")
    return f"email tracking on: reading every {sync_hours} h"


async def send_health_report(notifier, paused: bool):
    if paused or not _HEALTH:
        return
    await notifier.send_health(list(_HEALTH.values()))


async def health_handler(request):
    return web.Response(text="ok")


async def main():
    config = load_config(os.getenv("CONFIG_PATH", "config.yml"))
    Path("data").mkdir(exist_ok=True)
    Path("logs").mkdir(exist_ok=True)

    db = Database("data/jobs.db",
                  listing_max_days=config.search.listing_max_days)
    logger.info("%s", ensure_owner(db, os.environ))
    employer_tiers = EmployerTiers.from_config(config)
    profile = load_profile(os.getenv("PROFILE_PATH", "config/profile.yaml"))

    # Account no. 1 gets its expectations once, translated from config.yml and
    # the profile. Without them, /board/preferences would show it an invitee's
    # defaults, and the first save would erase its real settings.
    ensure_owner_preferences(db, config, profile)

    # OpenRouter exposes an OpenAI-shaped API: the OpenAI SDK is therefore
    # pointed at its base_url rather than using the Anthropic SDK.
    openrouter = AsyncOpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ["OPENROUTER_API_KEY"],
        default_headers={"X-Title": "job-hunter"},
    )
    notifier_module.set_baseline_city(config.finance.baseline_city)
    llm = LLMClient(
        openrouter,
        scoring_model=config.llm.scoring_model,
        application_model=config.llm.application_model,
        profile=profile,
        usage_db=db,
        price_per_mtok_in=config.llm.price_per_mtok_in,
        price_per_mtok_out=config.llm.price_per_mtok_out,
        prices=config.llm.scoring_price_eur_per_mtok,
        passion_axis=config.search.passion_axis,
    )

    gmail = build_gmail_client(os.environ)
    # Gmail per account: on when a web client and the encryption key are set.
    # Account no. 1's environment token then joins the table, and a single
    # loop reads every connected box.
    gmail_app = OAuthApp.from_env()
    # IMAP boxes need only the encryption key, not Google's client.
    imap_cipher = cipher_from_env()
    # "Sign in with Microsoft" (Outlook, Hotmail, Live): its own app.
    microsoft_app = MicrosoftApp.from_env() if imap_cipher is not None else None
    if gmail_app is not None:
        adopt_environment_token(db, gmail_app)

    users = UserRepository(db)
    scores = UserScores(db)
    multi_user = multi_user_enabled(config.search)

    # telegram.chat_id is now only a bootstrap: it links account no. 1 on first
    # start, once. Then everyone links themselves from /preferences, and an
    # unlinked account stays so.
    if seed_owner_chat_id(db, users, config.telegram.chat_id):
        logger.info("account no. 1 linked to Telegram from TELEGRAM_CHAT_ID "
                    "(bootstrap)")

    job_bot = JobBot(
        db=db, notifier=None, llm=llm, users=users,
        digest_size=config.search.digest_size,
        finance=config.finance,
        search=config.search,
        companies=config.companies,
        employer_tiers=employer_tiers,
        user_scores=scores,
    )
    telegram_app = job_bot.build_application_handler(config.telegram.token)

    notifier = TelegramNotifier(bot=telegram_app.bot)
    job_bot.set_notifier(notifier)  # bot and notifier share one Bot instance
    # The cycle and the weekly report talk to a notifier with the old
    # signatures: this facade routes operations to the admins and the
    # historical alert to account no. 1.
    cycle_channel = CycleChannel(notifier, db, users, multi_user=multi_user)

    extensions.ensure(extensions.current(reserved_ats=_ATS_CLASSES),
                      config.required_extensions)
    sources = build_sources(config)
    logger.info("%d sources configured", len(sources))
    collect_settings = search_plan.settings_from_config(config)

    def _owner_paused() -> bool:
        return is_paused(db, OWNER_USER_ID)

    async def _collect():
        await run_collect_cycle(sources, db, cycle_channel, llm, config.search,
                                config.finance, _HEALTH, paused=_owner_paused(),
                                employer_tiers=employer_tiers,
                                plan=collect_settings)
        # After the cycle, because it is what writes user_job_scores.
        if multi_user:
            await send_personal_alerts(db, notifier, users, scores)

    async def _digest():
        await run_digest(db, notifier, users, scores, config.search,
                         legacy_digest=send_daily_digest)
        # Friday: the weekly goal, for those who set one and are short.
        if datetime.now(ZoneInfo("Europe/Paris")).weekday() == 4:
            try:
                await send_goal_reminders(db, notifier, users)
            except Exception:
                logger.exception("weekly goal reminders failed")
        # Sunday: the week's recap, for those who asked for it.
        if datetime.now(ZoneInfo("Europe/Paris")).weekday() == 6:
            try:
                await send_weekly_recaps(db, notifier, users)
            except Exception:
                logger.exception("weekly recaps failed")

    async def _health():
        # The pause is judged admin by admin, in CycleChannel.
        await send_health_report(cycle_channel, paused=False)

    async def _calibration():
        await run_calibration_pass(db, llm, limit=25)
        # Free and local: each account's score against its ratings, for the
        # trend "My expectations" shows.
        try:
            fidelity.record_nightly(db, users.list_active())
        except Exception:
            logger.exception("nightly fidelity measurement failed")

    async def _mail():
        if imap_cipher is not None:
            try:
                await run_imap_sync_all(db, imap_cipher, llm, notifier, users,
                                        config.mail, microsoft_app=microsoft_app)
            except Exception:
                logger.exception("IMAP tracking failed")
        if gmail_app is not None:
            await run_mail_sync_all(db, gmail_app, llm, notifier, users,
                                    config.mail)
            return
        # Without the key: account no. 1's environment token alone, as before.
        await run_mail_sync(db, gmail, llm, owner_channel(notifier, users),
                            config.mail, paused=_owner_paused())

    # The health endpoint comes first, deliberately. Docker's HEALTHCHECK
    # depends on it, and a probe that only answered once Telegram is reached
    # would declare the process dead during any Telegram outage. All the
    # board's routes (static files included) go through the session. Multi-user
    # handlers read `request["user"]` and can neither work nor be protected
    # without this middleware; the language middleware comes after it, since it
    # reads the account's choice.
    app = web.Application(middlewares=[auth_middleware, language_middleware])
    app.router.add_get("/health", health_handler)
    add_auth_routes(app, db)

    async def _send_reset(user, url):
        language = user_language(user)
        await notifier.send_text(user.telegram_chat_id, gettext(
            language, "🔑 To choose a new password, open this link within the "
                      "hour: {url}\nNot you? Ignore this message.", url=url))
    app[RESET_SENDER] = _send_reset
    # Reset links and address confirmations by email (SMTP_* variables);
    # without them, resets go through Telegram as before.
    mailer = Mailer.from_env()
    app[MAILER] = mailer
    logger.info(mailer.describe())
    add_board_routes(app, db, ProspectSearcher(
        openrouter, config.llm.application_model, usage_db=db,
        cost_eur=llm.cost_eur,
        usd_to_eur=config.finance.currency_to_eur.get("USD", 0.92)),
        profile=yaml.safe_load(profile), cities=tuple(config.finance.cities),
        finance=config.finance, collect=collect_settings,
        multi_user_scoring=config.search.multi_user_scoring, llm=llm,
        search=config.search, gmail_app=gmail_app, imap_cipher=imap_cipher,
        microsoft_app=microsoft_app,
        public_origin=os.getenv("BOARD_PUBLIC_URL"))
    if register_scoring_hooks(app, db, config):
        logger.info("multi-user scoring on: the form recomputes stage 2 on "
                    "every save")
    add_session_routes(app, db)
    add_admin_routes(app, db, collect=collect_settings,
                     multi_user=config.search.multi_user_scoring,
                     sources=sources,
                     boards=source_monitor.declared_boards(config))
    link_settings = TelegramLinkSettings()
    add_telegram_routes(app, db, link_settings)
    for add_extension_routes in extensions.current(reserved_ats=_ATS_CLASSES).route_adders:
        add_extension_routes(app)
    runner = web.AppRunner(app)
    await runner.setup()

    # Two local sockets, never 0.0.0.0. The container runs in network_mode:
    # host: a bind on all interfaces would make the board — salaries and
    # profile included — reachable on the public IP.
    #
    # 127.0.0.1 serves the HEALTHCHECK, which queries localhost. Caddy runs on a bridge network and cannot reach this loopback: it goes through the Docker gateway address, which `extra_hosts: host-gateway` resolves for it. This address varies from one machine to another, so it is set without rebuilding the image.
    await web.TCPSite(runner, "127.0.0.1", 8081).start()
    logger.info("local API up on 127.0.0.1:8081")

    bridge = os.getenv("API_BRIDGE_HOST", "172.17.0.1")
    try:
        await web.TCPSite(runner, bridge, 8081).start()
        logger.info("API reachable by the proxy on %s:8081", bridge)
    except OSError as e:
        # A wrong gateway address must not prevent the bot from running: the
        # health check survives, the board answers 502, and the log says what
        # to fix.
        logger.error(
            "cannot listen on %s:8081 (%s) — the board will be "
            "unreachable from Caddy. Fix API_BRIDGE_HOST.", bridge, e
        )

    async def _backup():
        try:
            await asyncio.to_thread(backup.snapshot, label="daily")
        except Exception:
            logger.exception("daily backup of jobs.db failed")
            # No purge without the snapshot that still holds the rows.
            return
        try:
            purged = await asyncio.to_thread(db.purge_stale_rejections)
            if purged:
                logger.info("purged %d rejected offer(s) not seen for %d days",
                            purged, PURGE_REJECTED_AFTER_DAYS)
        except Exception:
            logger.exception("purge of old rejections failed")

    # Email tracking exists when there is a mailbox to read: account no. 1's
    # environment token, or connected accounts (Gmail per account on).
    mail_on = gmail.configured or gmail_app is not None or imap_cipher is not None
    scheduler = build_scheduler(_collect, _digest, _health, _calibration,
                                _mail if mail_on else None,
                                mail_hours=config.mail.sync_hours,
                                backup_fn=_backup)
    logger.info("%s", mail_startup_line(os.environ, config.mail.sync_hours))
    scheduler.start()

    await telegram_app.initialize()
    # getMe happened in initialize(): the name comes from the token itself, and
    # cannot diverge from a config. Before this line, the linking route answers
    # 503.
    link_settings.bot_username = telegram_app.bot.username
    logger.info("Telegram bot @%s: account linking open",
                link_settings.bot_username)
    await telegram_app.start()
    await telegram_app.updater.start_polling()
    logger.info("bot started, polling on")

    asyncio.create_task(run_startup(db, llm, config, _collect))

    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
