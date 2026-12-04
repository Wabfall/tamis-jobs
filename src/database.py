import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

from src import migrations
from src.dedup import (SOURCE_PRIORITY, company_key, content_fingerprint,
                       same_opening)
from src.i18n import lazy
from src.models import FeedbackExample, Job, Verdict
from src.salary import MAX_ANNUAL, MIN_ANNUAL

# Plausibility bounds shared with the scorer and the parsers: a single copy,
# otherwise they drift. A faulty parser has already produced seven-figure
# amounts, and they must not contaminate the bias measurement.
_MIN_ANNUAL, _MAX_ANNUAL = MIN_ANNUAL, MAX_ANNUAL

# Sources that return the whole board on every cycle: an offer that no longer
# appears has been withdrawn, so `last_seen` really measures whether it is
# still open. JobSpy only returns ads younger than `hours_old` and gets blocked
# regularly: its silence proves nothing, so the same reasoning cannot apply to
# it.
_BOARD_SOURCES = ("greenhouse", "ashby", "lever", "smartrecruiters")

# Reasons that describe a failure on our side, not a judgement of the offer:
# the row is forgotten at the next cycle so that the ad is tried again.
# `no_description` is one of them: the source does publish a description, the
# detail call simply did not happen this cycle. Filtering again is free, and
# only an offer that finally arrives described costs a model call. `budget`
# too: the offer was not annotated because those who wanted it were at their
# cap, or the global cap was reached. A top-up or the 1st of the month gets it
# annotated, if it is still online.
RETRYABLE_REASONS = ("llm_failed", "error", "no_description", "budget")

# Two missed collection cycles (6 h each) before considering that a board offer
# has disappeared, rather than one failed cycle.
_STALE_AFTER_HOURS = 48

# Beyond this, an aggregator's offer is no longer offered. Its silence proving
# nothing, its age decides: two weeks, no more.
LISTING_MAX_DAYS = 14

_PLACEHOLDERS = ",".join("?" * len(_BOARD_SOURCES))
# True for an offer one can still believe open. Aggregators went through
# unconditionally: a LinkedIn ad seen once stayed at the top of /top until it
# left its window, withdrawn or not.
#
# An offer a reader marked closed is not open, whatever its source says: an
# aggregator's ad stays listed for two weeks after the job is filled, and a
# career page can keep a filled role online for months.
_STILL_OPEN = (
    f"(((source IN ({_PLACEHOLDERS}) AND last_seen >= ?)"
    f" OR (source NOT IN ({_PLACEHOLDERS}) AND first_seen >= ?))"
    " AND closed_at IS NULL)"
)

logger = logging.getLogger(__name__)


def _still_open_params(now=None, listing_max_days: int = LISTING_MAX_DAYS) -> tuple:
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=_STALE_AFTER_HOURS)
    listing_cutoff = now - timedelta(days=listing_max_days)
    return (*_BOARD_SOURCES, cutoff.isoformat(),
            *_BOARD_SOURCES, listing_cutoff.isoformat())


def band_of(rating: int) -> str:
    """The band of a rating: what the `vote` column will carry.

    The 3 has its own word. Filing it under `up` or `down` would send it to the
    model as a clear-cut example when it is exactly the opposite; leaving
    `vote` empty would cost removing a NOT NULL from a table in service, for
    the same information.
    """
    if rating >= 4:
        return "up"
    if rating <= 2:
        return "down"
    return "meh"


# Progression rank of an application status. `rejected` and `withdrawn` are
# not in it: they are not steps but exits, reachable from anywhere. `answered`
# keeps its historical rank: a reply that is neither an interview nor a
# refusal (Gmail's "other" intent, an hand-written "replied").
_STATUS_RANK = {
    "prepared": 0, "sent": 1, "acknowledged": 2, "interview": 3, "answered": 4,
    "offer": 5, "accepted": 6,
}

# The ends of an application's story. Email tracking never writes past them.
APPLICATION_EXITS = ("rejected", "withdrawn")

# Who moved an application: the board, Telegram, the mailbox, or the
# migration that gave the rows already there their first event.
APPLICATION_SOURCES = ("web", "telegram", "gmail", "backfill")

# Days between sending and the reminder to follow up.
FOLLOW_UP_DAYS = 7

# Vocabularies of the small prospecting CRM. They live close to persistence so
# that the API, the CSV import and future scripts share exactly the same
# values. The values are stored data: they stay as written.
OUTREACH_LANES = ("cdi", "freelance")
OUTREACH_SEGMENTS = (
    "music", "sport", "prestige", "data_tech", "intermediary", "mission",
)
OUTREACH_PRIORITIES = ("P0", "P1", "P2")
OUTREACH_STATUSES = (
    "a_rechercher", "contact_identifie", "a_contacter", "contacte",
    "reponse", "echange", "opportunite", "clos",
)
OUTREACH_CONTACT_KINDS = (
    "peer", "manager", "recruiter", "intermediary", "warm_intro",
)
OUTREACH_ACTION_TYPES = (
    "linkedin_invite", "linkedin_message", "email", "intro_request",
    "call", "event", "apply", "verify",
)
OUTREACH_ACTION_STATES = ("planned", "done", "cancelled")
OUTREACH_ACTION_RESULTS = (
    "no_reply", "reply", "meeting", "introduction", "opportunity", "closed",
)
_OUTREACH_NEEDS_NEXT_ACTION = (
    "contacte", "reponse", "echange", "opportunite",
)


def advances(current: str | None, target: str) -> bool:
    """True if going from `current` to `target` moves the application forward.

    The golden rule of email tracking: a status never moves back, except to
    `rejected`. An automatic acknowledgement arriving after an interview
    invitation does not demote the application; a rejection, though, can arrive
    at any moment, including after an interview.

    Without this rule, the automation would silently destroy information the
    user entered themselves — which is enough to make them stop trusting the
    whole tracking.
    """
    if current in APPLICATION_EXITS:
        return False
    if target in APPLICATION_EXITS:
        return True
    if current is None:
        return True
    return _STATUS_RANK.get(target, -1) > _STATUS_RANK.get(current, -1)


# Rejected offers no longer published for this many days are deleted: they
# will not come back (an offer seen again renews `last_seen`), and the table
# grew by every rejection ever read. Retained offers are never purged.
PURGE_REJECTED_AFTER_DAYS = 60


class _ClosingConnection(sqlite3.Connection):
    """`with` commits (or rolls back), then closes.

    sqlite3's own `with` only ends the transaction: every `_conn()` left an
    open connection behind until the garbage collector found it. Every
    caller uses `with self._conn() as conn`, so closing at the end of the
    block changes nothing for them.
    """

    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self.close()


class Database:
    def __init__(self, path: str, listing_max_days: int = LISTING_MAX_DAYS):
        self._path = path
        self._listing_max_days = listing_max_days
        self._use_wal()
        self._init_schema()

    def _use_wal(self) -> None:
        """Write-ahead log: readers no longer wait for the writer.

        The board reads while the cycle writes, from a thread and from the
        event loop that also carries Telegram; with the default rollback
        journal, a read during a write could hit `database is locked`. The
        mode is stored in the file: set once, every later connection has it.
        """
        conn = sqlite3.connect(self._path, timeout=30)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        finally:
            conn.close()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, timeout=5,
                               factory=_ClosingConnection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        # The three prospecting tables form an aggregate: deleting an account
        # must delete its contacts and actions. SQLite turns foreign keys off
        # per connection, not per database, so the pragma must be replayed here
        # rather than once at initialisation.
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self):
        with self._conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    url TEXT NOT NULL,
                    title TEXT,
                    company TEXT,
                    location TEXT,
                    country TEXT,
                    remote INTEGER DEFAULT 0,
                    salary_min INTEGER,
                    salary_max INTEGER,
                    currency TEXT,
                    description TEXT,
                    posted_at TEXT,
                    theme TEXT,
                    board TEXT,
                    score INTEGER,
                    score_growth INTEGER,
                    score_passion INTEGER,
                    score_stack INTEGER,
                    score_money INTEGER,
                    summary TEXT,
                    risks TEXT,
                    also_in TEXT,
                    language_required TEXT,
                    net_delta_eur INTEGER,
                    score_housing INTEGER,
                    salary_is_estimated INTEGER DEFAULT 0,
                    salary_confidence TEXT,
                    housing_difficulty INTEGER,
                    housing_note TEXT,
                    salary_estimate_min INTEGER,
                    salary_estimate_max INTEGER,
                    seniority_fit TEXT,
                    missing_skills TEXT,
                    tier TEXT DEFAULT 'C',
                    contract TEXT DEFAULT 'permanent',
                    digested INTEGER DEFAULT 0,
                    work_mode TEXT,
                    filter_reason TEXT,
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    alerted INTEGER DEFAULT 0
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS feedback (
                    job_id TEXT PRIMARY KEY,
                    vote TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    rating INTEGER,
                    comment TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS applications (
                    job_id TEXT PRIMARY KEY,
                    generated_at TEXT NOT NULL,
                    letter_path TEXT,
                    -- prepared | sent | answered | rejected
                    status TEXT NOT NULL DEFAULT 'prepared',
                    status_at TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)
            # The log of the emails read. `CREATE TABLE IF NOT EXISTS` is
            # enough to make it appear on a database already in service: unlike
            # a column, a whole table needs no schema upgrade, it is created at
            # the next opening.
            #
            # The emails' body is not in it, and must never get in: `jobs.db`
            # travels as a snapshot to the workstation for score analyses, and
            # pouring a mailbox archive into it would turn a working file into
            # sensitive data. Subject, sender and date are enough for
            # everything the tracking shows.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS email_events (
                    message_id TEXT PRIMARY KEY,
                    thread_id  TEXT,
                    received_at TEXT NOT NULL,
                    sender     TEXT NOT NULL,
                    subject    TEXT NOT NULL,
                    job_id     TEXT,
                    intent     TEXT,
                    confidence TEXT,
                    applied    INTEGER DEFAULT 0,
                    decided_at TEXT
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_email_events_job "
                "ON email_events(job_id)"
            )
            conn.execute("""
                CREATE TABLE IF NOT EXISTS outreach_accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    city TEXT,
                    lane TEXT NOT NULL,
                    segment TEXT NOT NULL,
                    tier TEXT,
                    priority TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'a_rechercher',
                    reason TEXT,
                    source_url TEXT,
                    verified_at TEXT,
                    next_action_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            # The expression handles both case and a missing city. Name and
            # city are also stripped before writing: "Akeneo" and " AKENEO "
            # therefore cannot become two accounts.
            conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_outreach_account_identity
                ON outreach_accounts(lower(name), lower(coalesce(city, '')))
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS outreach_contacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL REFERENCES outreach_accounts(id)
                        ON DELETE CASCADE,
                    full_name TEXT NOT NULL,
                    role TEXT,
                    contact_kind TEXT NOT NULL,
                    linkedin_url TEXT UNIQUE,
                    public_email TEXT,
                    source_url TEXT,
                    intro_via TEXT,
                    verified_at TEXT,
                    notes TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS outreach_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL REFERENCES outreach_accounts(id)
                        ON DELETE CASCADE,
                    contact_id INTEGER REFERENCES outreach_contacts(id)
                        ON DELETE SET NULL,
                    job_id TEXT REFERENCES jobs(id) ON DELETE SET NULL,
                    prospect_urn TEXT,
                    action_type TEXT NOT NULL,
                    state TEXT NOT NULL,
                    due_at TEXT,
                    occurred_at TEXT,
                    draft TEXT,
                    note TEXT,
                    result TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_outreach_actions_due
                ON outreach_actions(state, due_at)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_outreach_contacts_account
                ON outreach_contacts(account_id)
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_first_seen ON jobs(first_seen)"
            )
            self._add_missing_columns(conn)

        # The numbered migrations start from the historical schema just
        # ensured. Their own connection (a distinct name: `conn` above, from
        # `with self._conn()`, is already out of scope but there is no point
        # shadowing it): they switch to autocommit and turn foreign keys off,
        # which must not be left on a connection opened by `_conn`. The timeout
        # is raised to 30 s: recreating a table on real data can exceed the
        # default 5 s, and `BEGIN IMMEDIATE` would then raise `database is
        # locked`.
        mig_conn = sqlite3.connect(self._path, timeout=30)
        try:
            migrations.apply_migrations(mig_conn)
        finally:
            mig_conn.close()

    # Columns added after the first deployment. CREATE TABLE IF NOT EXISTS
    # leaves an existing table intact, so an already deployed database would
    # refuse inserts without this schema upgrade.
    _LATER_COLUMNS = {
        "also_in": "TEXT",
        "score_housing": "INTEGER",
        "salary_is_estimated": "INTEGER DEFAULT 0",
        "salary_confidence": "TEXT",
        "housing_difficulty": "INTEGER",
        "housing_note": "TEXT",
        "salary_estimate_min": "INTEGER",
        "salary_estimate_max": "INTEGER",
        "seniority_fit": "TEXT",
        "board": "TEXT",
        "missing_skills": "TEXT",
        "tjm_min": "INTEGER",
        "tjm_max": "INTEGER",
        "duration_months": "INTEGER",
        "renewable": "INTEGER",
        "description_partial": "INTEGER DEFAULT 0",
        "tier": "TEXT DEFAULT 'C'",
        "contract": "TEXT DEFAULT 'permanent'",
        # Marks an offer already offered in a digest. The digest was limited to
        # `first_seen >= 24 h`: what did not fit in the day's five left the
        # window the next day and was never offered again.
        "digested": "INTEGER DEFAULT 0",
        # On site, hybrid or remote: the `remote` boolean confused the last
        # two, and knew nothing of the first.
        "work_mode": "TEXT",
        # What the model reads from the ad beyond the three axes. Added on
        # 2026-09-20: the score could say nothing about the job's family, which
        # is nonetheless what decides the ratings.
        "role_family": "TEXT",
        "years_required": "INTEGER",
        "onsite_days_per_week": "INTEGER",
    }

    # Same reason, on the applications table: tracking arrived after the first
    # deployment.
    _LATER_APPLICATION_COLUMNS = {
        "status": "TEXT NOT NULL DEFAULT 'prepared'",
        "status_at": "TEXT",
    }

    # The verdict's reasons, as JSON. The vote alone says the score was wrong;
    # the reason says where. That is the difference between a label and a
    # measurement.
    #
    # `rating` (1 to 5) and `comment` came next: the binary vote crushed the
    # gap between the offer one wants and the one one would take for lack of
    # anything better, and none of the closed reasons can carry a sentence.
    _LATER_FEEDBACK_COLUMNS = {
        "reasons": "TEXT",
        "rating": "INTEGER",
        "comment": "TEXT",
    }

    def _add_missing_columns(self, conn: sqlite3.Connection):
        for table, columns in (
            ("jobs", self._LATER_COLUMNS),
            ("applications", self._LATER_APPLICATION_COLUMNS),
            ("feedback", self._LATER_FEEDBACK_COLUMNS),
        ):
            present = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            for column, ddl in columns.items():
                if column not in present:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
                    logger.info("column %s added to table %s", column, table)

    # --- jobs ----------------------------------------------------------------

    def exists(self, job_id: str) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            return row is not None

    def save(self, job: Job, filter_reason: Optional[str]):
        with self._conn() as conn:
            conn.execute(f"""
                INSERT OR IGNORE INTO jobs
                (id, source, url, title, company, location, country, remote,
                 salary_min, salary_max, currency, description, posted_at, theme,
                 board,
                 score, score_growth, score_passion, score_stack, score_money,
                 summary, risks, summary_en, risks_en, also_in,
                 language_required, net_delta_eur,
                 score_housing, salary_is_estimated, salary_confidence,
                 housing_difficulty, housing_note,
                 salary_estimate_min, salary_estimate_max, seniority_fit,
                 missing_skills,
                 tjm_min, tjm_max, duration_months, renewable,
                 description_partial, tier, contract, work_mode,
                 role_family, years_required, onsite_days_per_week,
                 sectors, technologies, esn,
                 filter_reason, first_seen, last_seen, alerted)
                VALUES ({",".join("?" * 54)})
            """, (
                job.id, job.source, job.url, job.title, job.company,
                job.location, job.country, int(job.remote),
                job.salary_min, job.salary_max, job.currency,
                job.description,
                job.posted_at.isoformat() if job.posted_at else None,
                job.theme,
                job.board,
                job.score, job.score_growth, job.score_passion,
                job.score_stack, job.score_money,
                job.summary, json.dumps(job.risks),
                job.summary_en, json.dumps(job.risks_en),
                json.dumps(job.also_in),
                job.language_required,
                job.net_delta_eur, job.score_housing,
                int(job.salary_is_estimated), job.salary_confidence,
                job.housing_difficulty, job.housing_note,
                job.salary_estimate_min, job.salary_estimate_max,
                job.seniority_fit,
                json.dumps(job.missing_skills),
                job.tjm_min, job.tjm_max, job.duration_months,
                None if job.renewable is None else int(job.renewable),
                int(job.description_partial),
                job.tier, job.contract, job.work_mode,
                job.role_family, job.years_required, job.onsite_days_per_week,
                None if job.sectors is None else json.dumps(job.sectors),
                None if job.technologies is None else json.dumps(job.technologies),
                None if job.esn is None else int(job.esn),
                filter_reason,
                job.first_seen.isoformat(), job.last_seen.isoformat(),
                int(job.alerted),
            ))
            # Apart from the INSERT, so that its 54 columns stay as they
            # are; same connection, same transaction.
            conn.execute(
                """UPDATE jobs SET fingerprint = COALESCE(fingerprint, ?),
                                   company_key = COALESCE(company_key, ?)
                   WHERE id = ?""",
                (content_fingerprint(job), company_key(job.company), job.id))

    # How far back a near twin is looked for: an opening reposted after two
    # months is, for the reader, a new one.
    _TWIN_WINDOW_DAYS = 60

    def find_twin(self, job: Job,
                  aliases: Optional[dict[str, str]] = None) -> Optional[str]:
        """The id of a retained offer with the same content, read before.

        The same opening published on another board, or under another URL:
        `dedup.deduplicate` catches it within a cycle, this across cycles
        (audit bug 11). Only a retained offer counts: a twin set aside for a
        retryable reason must not block the one that may pass.

        Three tries, the cheapest first: the exact fingerprint; the
        fingerprint of an offer a reader hid as a duplicate (the same ad
        published again leads to the offer it was merged into); then the
        same employer's recent offers through `dedup.same_opening`.
        `aliases` are the spellings readers' reports taught
        (`dedup.learned_aliases`).
        """
        fingerprint = content_fingerprint(job)
        with self._conn() as conn:
            row = conn.execute(
                """SELECT id FROM jobs WHERE fingerprint = ? AND id != ?
                     AND filter_reason IS NULL
                   ORDER BY first_seen LIMIT 1""",
                (fingerprint, job.id)).fetchone()
            if row:
                return row["id"]
            row = conn.execute(
                """SELECT k.id FROM jobs h JOIN jobs k
                          ON h.filter_reason = 'duplicate:' || k.id
                   WHERE h.fingerprint = ? AND h.id != ?
                     AND k.filter_reason IS NULL
                   ORDER BY k.first_seen LIMIT 1""",
                (fingerprint, job.id)).fetchone()
            if row:
                return row["id"]
            key = company_key(job.company, aliases)
            if not key:
                return None
            spellings = {key} | {k for k, v in (aliases or {}).items() if v == key}
            since = (datetime.now(timezone.utc)
                     - timedelta(days=self._TWIN_WINDOW_DAYS)).isoformat()
            marks = ",".join("?" * len(spellings))
            candidates = conn.execute(
                f"""SELECT * FROM jobs
                    WHERE company_key IN ({marks}) AND id != ?
                      AND filter_reason IS NULL AND first_seen >= ?
                    ORDER BY first_seen LIMIT 200""",
                (*sorted(spellings), job.id, since)).fetchall()
        for candidate in candidates:
            if same_opening(self._row_to_job(candidate), job, aliases):
                return candidate["id"]
        return None

    def seen_elsewhere(self, job_ids) -> dict:
        """For each offer, the other boards that published it and when it was
        last put back online: `{id: {"sources": [...], "reposted_at": iso}}`.

        Twins are rows kept with `filter_reason = "duplicate:<id>"`, in the
        same cycle (`dedup.split_duplicates`) or a later one (`find_twin`).
        A twin first seen two weeks after the offer counts as a repost.
        """
        wanted = set(job_ids)
        if not wanted:
            return {}
        out: dict = {}
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT d.filter_reason AS reason, d.source AS source,
                          d.first_seen AS seen, o.first_seen AS original
                     FROM jobs d JOIN jobs o ON o.id = substr(d.filter_reason, 11)
                    WHERE d.filter_reason LIKE 'duplicate:%'""").fetchall()
        for row in rows:
            job_id = row["reason"][len("duplicate:"):]
            if job_id not in wanted:
                continue
            entry = out.setdefault(job_id, {"sources": [], "reposted_at": None})
            if row["source"] and row["source"] not in entry["sources"]:
                entry["sources"].append(row["source"])
            try:
                later = (datetime.fromisoformat(row["seen"]) - datetime.fromisoformat(row["original"])).days >= 14
            except (TypeError, ValueError):
                later = False
            if later and (entry["reposted_at"] is None or row["seen"] > entry["reposted_at"]):
                entry["reposted_at"] = row["seen"]
        return out

    def get_filter_reason(self, job_id: str) -> Optional[str]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT filter_reason FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
        return row["filter_reason"] if row else None

    def forget(self, job_id: str):
        """Drop a row so the posting can be reconsidered from scratch.

        Used when a cycle failed to reach the model: without this, the stable
        id would blacklist that posting for good.
        """
        with self._conn() as conn:
            conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))

    def recheck_accepted(self, search, *, esn_ok_cdi: bool = False,
                         multi_user: bool = False) -> dict:
        """Judges the KEPT offers again against the current rules.

        `forget_rule_rejections` can only propagate a widening: it takes back
        what had been rejected. A tightening had no path. An offer accepted
        under old rules kept `filter_reason` NULL forever and stayed a digest
        candidate — measured on 2026-09-13: after switching to France, 1002
        European offers collected under the August profile kept feeding /top.

        Returns the count per reason. No offer is deleted: it gets its reason,
        so `/reconsider` can still bring it back if the rule loosens again.

        `multi_user`: only the rules that depend on no account
        (`passes_common_filters`), as collection applies them on that path.
        The title, seniority and consultancy rules are each account's, judged
        by `personal_scoring.hard_filter` at scoring time: applying account
        no. 1's here set aside 7,562 offers other accounts wanted
        (2026-11-30, restored from a backup).
        """
        from src.filters import passes_common_filters, passes_mandatory_filters

        reason_counts: dict[str, int] = {}
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE filter_reason IS NULL"
            ).fetchall()
            for row in rows:
                job = self._row_to_job(row)
                if multi_user:
                    passes, reason = passes_common_filters(job, search)
                else:
                    passes, reason = passes_mandatory_filters(
                        job, search, esn_ok_cdi=esn_ok_cdi)
                if passes:
                    continue
                conn.execute(
                    "UPDATE jobs SET filter_reason = ? WHERE id = ?",
                    (reason, row["id"]),
                )
                reason_counts[reason.split(":")[0]] = reason_counts.get(reason.split(":")[0], 0) + 1
        return reason_counts

    def refresh_esn_flags(self, names: list[str]) -> int:
        """Marks the kept offers the consultancy rule now recognises.

        On the multi-user path the fact is computed once, at collection
        (`Job.esn`), and each account's `hard_filter` reads it: a name added to
        `config.yml › esn` reached only new offers. Returns how many kept
        offers were marked. Never unmarks: a name removed from the list
        proves nothing about the text.
        """
        from src.esn import is_esn

        with self._conn() as conn:
            rows = conn.execute(
                """SELECT id, company, description FROM jobs
                   WHERE filter_reason IS NULL AND COALESCE(esn, 0) = 0"""
            ).fetchall()
            hits = [row["id"] for row in rows
                    if is_esn(row["company"], row["description"], names)]
            conn.executemany("UPDATE jobs SET esn = 1 WHERE id = ?",
                             [(job_id,) for job_id in hits])
        return len(hits)

    def refresh_volatile(self, job: Job):
        """Refreshes the fields a new collection can correct.

        `save` inserts with OR IGNORE and the cycle moves on as soon as
        `exists` answers true: a column added afterwards therefore kept its
        default value forever. Measured on 2026-09-13: the 179 Free-Work
        missions were stored as `contract = 'permanent'`, and the Telegram
        message announced them all as permanent jobs.

        Only touches the fields the source restates on every cycle. The model's
        score and verdicts are not among them: they cost a call, and `/rescore`
        redoes them.
        """
        with self._conn() as conn:
            conn.execute(
                """UPDATE jobs SET contract = ?, tier = ?, tjm_min = ?,
                   tjm_max = ?, duration_months = ?, renewable = ?,
                   remote = ?, work_mode = ?
                   WHERE id = ?""",
                (job.contract, job.tier, job.tjm_min, job.tjm_max,
                 job.duration_months,
                 None if job.renewable is None else int(job.renewable),
                 int(job.remote), job.work_mode,
                 job.id),
            )

    def forget_rule_rejections(self, prefix: Optional[str] = None) -> int:
        """Drop rows rejected by a rule, so the current rules judge them again.

        A stored rejection freezes the verdict of the config that was in force
        that day. The collection cycle checks `exists` first, so a posting
        rejected as `title:out_of_scope` stays rejected for as long as it is
        online, however much the signals have been widened since: a change to
        the rules only ever reached new publications.

        Re-filtering costs nothing — the rules are local — and only the
        postings that now pass reach the model.
        """
        with self._conn() as conn:
            if prefix:
                cursor = conn.execute(
                    "DELETE FROM jobs WHERE filter_reason LIKE ?",
                    (f"{prefix}:%",),
                )
            else:
                # Failures are already retried on their own: deleting them here
                # would lose their trace for nothing.
                cursor = conn.execute(
                    f"""DELETE FROM jobs
                        WHERE filter_reason IS NOT NULL
                          AND filter_reason NOT IN
                              ({",".join("?" * len(RETRYABLE_REASONS))})""",
                    RETRYABLE_REASONS,
                )
            return cursor.rowcount

    def purge_stale_rejections(self, days: int = PURGE_REJECTED_AFTER_DAYS) -> int:
        """Deletes the rejected offers not seen for `days` days; returns how
        many.

        Only rejections: a retained offer, even expired, carries scores and
        verdicts. And never a row someone judged, applied to or took notes
        on, whatever its reason: none of that may lose its offer.
        """
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._conn() as conn:
            cursor = conn.execute(
                """DELETE FROM jobs
                   WHERE filter_reason IS NOT NULL AND last_seen < ?
                     AND id NOT IN (SELECT job_id FROM feedback)
                     AND id NOT IN (SELECT job_id FROM applications
                                    WHERE job_id IS NOT NULL)
                     AND id NOT IN (SELECT target_id FROM opportunity_notes
                                    WHERE kind = 'job')
                     AND id NOT IN (SELECT target_id FROM opportunity_events
                                    WHERE kind = 'job')""",
                (cutoff,))
            return cursor.rowcount

    def update_last_seen(self, job_id: str):
        with self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET last_seen = ? WHERE id = ?",
                (datetime.now(timezone.utc).isoformat(), job_id),
            )

    def mark_alerted(self, job_id: str):
        with self._conn() as conn:
            conn.execute("UPDATE jobs SET alerted = 1 WHERE id = ?", (job_id,))

    def get_by_id(self, job_id: str) -> Optional[Job]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
        return self._row_to_job(row) if row else None

    def get_stored_failures(self, *, limit: int, max_age_days: int) -> list[Job]:
        """Offers a model failure left behind, still young enough to matter.

        `error` and `llm_failed` were only retried when a source brought the
        offer back, which a rotating search (JobSpy) rarely does: 906 offers of
        the 2026-11-06 OpenRouter outage were still stuck three weeks later
        (users audit, 2026-11-30). Oldest first, so a backlog drains in order.
        `budget` and `no_description` stay with the source: the first is a
        decision, the second needs the page again.
        """
        since = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT * FROM jobs
                   WHERE filter_reason IN ('error', 'llm_failed')
                     AND COALESCE(posted_at, first_seen) >= ?
                   ORDER BY first_seen
                   LIMIT ?""",
                (since, limit),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def get_recent(self, hours: int = 24) -> list[Job]:
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT * FROM jobs
                   WHERE first_seen >= ? AND filter_reason IS NULL
                   ORDER BY score DESC""",
                (since,),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def get_digest_candidates(self, threshold: int, days: int = 30) -> list[Job]:
        """Postings worth a digest, best first, never shown twice.

        The window used to be the last 24 hours, which silently threw away the
        surplus: measured on 2026-09-10, Greenhouse and Ashby alone yield some
        36 qualifying postings a week, and the digest shows five a day. What
        did not fit left the window overnight and was never proposed again.

        A `digested` flag replaces the window. The backlog therefore carries
        over to the next morning instead of evaporating, and a quiet day
        catches up on a busy one. `alerted` postings are excluded — they were
        already sent on their own — as are those a board has stopped
        returning.
        """
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._conn() as conn:
            rows = conn.execute(
                f"""SELECT * FROM jobs
                   WHERE first_seen >= ?
                     AND filter_reason IS NULL
                     AND score >= ?
                     AND alerted = 0
                     AND digested = 0
                     AND added_by IS NULL
                     AND {_STILL_OPEN}
                   ORDER BY score DESC""",
                (since, threshold, *_still_open_params(listing_max_days=self._listing_max_days)),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def mark_digested(self, job_ids: list[str]):
        """Removes from the stock the offers actually offered this morning."""
        if not job_ids:
            return
        with self._conn() as conn:
            conn.executemany(
                "UPDATE jobs SET digested = 1 WHERE id = ?",
                [(job_id,) for job_id in job_ids],
            )

    def count_digest_backlog(self, threshold: int, days: int = 30) -> int:
        """How many offers are still waiting for their turn in the digest."""
        return len(self.get_digest_candidates(threshold, days=days))

    def get_top(self, limit: int = 10, days: int = 14) -> list[Job]:
        """Best postings still believed to be open.

        Filtering on `first_seen` alone proposed ads taken down days ago: a
        posting first seen thirteen days back and removed ten days back still
        led the ranking, and the time wasted on it is the user's.
        """
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._conn() as conn:
            rows = conn.execute(
                f"""SELECT * FROM jobs
                   WHERE first_seen >= ? AND filter_reason IS NULL
                     AND score IS NOT NULL
                     AND added_by IS NULL
                     AND {_STILL_OPEN}
                   ORDER BY score DESC LIMIT ?""",
                (since, *_still_open_params(listing_max_days=self._listing_max_days), limit),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def get_board(self, *, user_id: int) -> list[tuple[Job, Verdict, Optional[str]]]:
        """Everything one can still believe open, verdict and status included.

        No score threshold and no limit, unlike `get_top`: the board serves to
        judge the stock, including what the digest never offered. No
        `first_seen` window either — `_STILL_OPEN` already carries
        `listing_max_days`, and adding a second one would make the "all" filter
        lie.

        `_STILL_OPEN`'s column names are not prefixed: `feedback` and
        `applications` have no `source`, `first_seen` or `last_seen`, so they
        resolve on `jobs` without ambiguity.

        The `user_id` filter is in the `ON` and not in the `WHERE`: in the
        `WHERE`, it would make the offers this user has not judged yet
        disappear (the LEFT JOIN then only returns NULL columns, and a `WHERE
        f.user_id = ?` rejects them).
        """
        with self._conn() as conn:
            rows = conn.execute(
                f"""SELECT jobs.*, f.vote AS vote, f.reasons AS reasons,
                           f.rating AS rating, f.comment AS comment,
                           a.status AS status
                    FROM jobs
                    LEFT JOIN feedback f
                           ON f.job_id = jobs.id AND f.user_id = ?
                    LEFT JOIN applications a
                           ON a.job_id = jobs.id AND a.user_id = ?
                    WHERE filter_reason IS NULL
                      AND (score IS NOT NULL OR jobs.added_by = ?)
                      AND (jobs.added_by IS NULL OR jobs.added_by = ?)
                      AND ({_STILL_OPEN} OR a.job_id IS NOT NULL)
                    ORDER BY score DESC, jobs.id""",
                (user_id, user_id, user_id, user_id,
                 *_still_open_params(listing_max_days=self._listing_max_days)),
            ).fetchall()
        return [
            (
                self._row_to_job(row),
                Verdict(
                    row["rating"], row["vote"],
                    json.loads(row["reasons"]) if row["reasons"] else [],
                    row["comment"],
                ),
                row["status"],
            )
            for row in rows
        ]

    def search(self, term: str, limit: int = 10) -> list[Job]:
        pattern = f"%{term.lower()}%"
        with self._conn() as conn:
            rows = conn.execute(
                f"""SELECT * FROM jobs
                   WHERE filter_reason IS NULL
                     AND (LOWER(title) LIKE ? OR LOWER(company) LIKE ?)
                     AND added_by IS NULL
                     AND {_STILL_OPEN}
                   ORDER BY score DESC LIMIT ?""",
                (pattern, pattern, *_still_open_params(listing_max_days=self._listing_max_days), limit),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def get_filter_reason_counts(self, hours: int = 24) -> dict[str, int]:
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT filter_reason, COUNT(*) AS n FROM jobs
                   WHERE first_seen >= ? AND filter_reason IS NOT NULL
                   GROUP BY filter_reason ORDER BY n DESC""",
                (since,),
            ).fetchall()
        return {r["filter_reason"]: r["n"] for r in rows}

    def get_salary_observations(self) -> list[tuple[float, float, str | None]]:
        """(estimate_eur, published_amount, currency) for every published salary.

        Only rows where the salary came from the ad, never from a previous
        estimate: comparing an estimate to itself would measure nothing.
        """
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT salary_estimate_min, salary_estimate_max,
                          salary_min, salary_max, currency
                   FROM jobs
                   WHERE salary_is_estimated = 0
                     AND salary_min BETWEEN ? AND ?
                     AND COALESCE(salary_max, salary_min) BETWEEN ? AND ?
                     AND salary_estimate_min IS NOT NULL""",
                (_MIN_ANNUAL, _MAX_ANNUAL, _MIN_ANNUAL, _MAX_ANNUAL),
            ).fetchall()
        return [
            (
                (r["salary_estimate_min"] + (r["salary_estimate_max"] or r["salary_estimate_min"])) / 2,
                (r["salary_min"] + (r["salary_max"] or r["salary_min"])) / 2,
                r["currency"],
            )
            for r in rows
        ]

    def get_jobs_awaiting_estimate(self, limit: int) -> list[Job]:
        """Postings that published a salary but have no blind estimate yet.

        Deliberately ignores filter_reason: a US posting is useless as an
        opportunity but valuable as a measurement, and it is precisely the
        filtered ones that carry published salaries today.

        Ordered by how little is known about each market, not by recency. A
        factor is only ever applied to the market it was measured on, and the
        market that matters here is the euro zone; spending the daily budget
        on the newest ads meant spending it on US listings, whose bucket was
        long past the threshold while the euro bucket stayed empty forever.
        """
        with self._conn() as conn:
            rows = conn.execute(
                """WITH measured AS (
                       SELECT COALESCE(UPPER(currency), 'EUR') AS market,
                              COUNT(*) AS n
                       FROM jobs
                       WHERE salary_estimate_min IS NOT NULL
                         AND salary_is_estimated = 0
                       GROUP BY 1
                   )
                   SELECT j.* FROM jobs j
                   LEFT JOIN measured m
                          ON m.market = COALESCE(UPPER(j.currency), 'EUR')
                   WHERE j.salary_min BETWEEN ? AND ?
                     AND COALESCE(j.salary_max, j.salary_min) BETWEEN ? AND ?
                     AND j.salary_is_estimated = 0
                     AND j.salary_estimate_min IS NULL
                   ORDER BY COALESCE(m.n, 0) ASC, j.first_seen DESC
                   LIMIT ?""",
                (_MIN_ANNUAL, _MAX_ANNUAL, _MIN_ANNUAL, _MAX_ANNUAL, limit),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def set_salary_estimate(self, job_id: str, low: int | None, high: int | None):
        with self._conn() as conn:
            conn.execute(
                """UPDATE jobs SET salary_estimate_min = ?, salary_estimate_max = ?
                   WHERE id = ?""",
                (low, high, job_id),
            )

    # --- rescoring -----------------------------------------------------------

    def get_scored_jobs(self) -> list[Job]:
        """Every retained posting whose LLM axes are known.

        The axes are what the model was paid for; the weighted total is plain
        arithmetic on top. Re-weighting the corpus therefore costs nothing,
        which is what makes tuning measurable instead of prospective.
        """
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT * FROM jobs
                   WHERE filter_reason IS NULL
                     AND score_growth IS NOT NULL
                     AND score_stack IS NOT NULL
                     AND score_passion IS NOT NULL"""
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def update_scores(self, job: Job):
        """Write back only the fields a re-weighting can legitimately change."""
        with self._conn() as conn:
            conn.execute(
                """UPDATE jobs SET score = ?, score_money = ?, score_housing = ?,
                                   net_delta_eur = ?, housing_difficulty = ?,
                                   housing_note = ?, tier = ?
                   WHERE id = ?""",
                (job.score, job.score_money, job.score_housing,
                 job.net_delta_eur, job.housing_difficulty, job.housing_note,
                 job.tier, job.id),
            )

    def update_annotations(self, job: Job):
        """Writes everything a full reading by the model has just produced.

        Distinct from `update_scores`, which only replays the formula on the
        axes already in the database, without calling the model again: it can
        therefore only legitimately change what a new weight or a new cost
        table moves. Here `apply_score` has just run on a real model answer
        (`llm.score_job`, in the backfill): everything it writes on `job` must
        survive, otherwise the model call is paid for then thrown away at the
        first reopening of the connection. Before this fix, only nine columns
        were written: `risks`, `missing_skills` and the second pass's salary
        estimate silently disappeared, and the stock kept showing the user
        (notifier, /desk) the old prompt's verdicts.

        `risks` and `missing_skills` are lists: encoded as JSON, as `save`
        already does for the same columns. `salary_is_estimated` is a boolean:
        converted to an integer before writing, as everywhere else in this
        class — SQLite has no boolean type.

        The salary (`salary_min`, `salary_max`, `currency`,
        `salary_is_estimated`, `salary_confidence`) is written too. There is no
        risk of overwriting a published salary with an estimate: `apply_score`
        only touches these fields in memory when the offer did not already have
        them (`job.salary_min is None`, checked before the call that filled
        `job`). When the offer already announced a salary, `job` still carries,
        at this point, exactly the value already in the database — rewriting it
        therefore has no effect, never a regression.
        """
        with self._conn() as conn:
            conn.execute(
                """UPDATE jobs SET role_family = ?, years_required = ?,
                                   onsite_days_per_week = ?,
                                   score_growth = ?, score_passion = ?,
                                   score_stack = ?, score_money = ?,
                                   score_housing = ?, summary = ?,
                                   risks = ?, summary_en = ?, risks_en = ?,
                                   language_required = ?,
                                   seniority_fit = ?, missing_skills = ?,
                                   net_delta_eur = ?, housing_difficulty = ?,
                                   housing_note = ?,
                                   salary_min = ?, salary_max = ?, currency = ?,
                                   salary_is_estimated = ?, salary_confidence = ?,
                                   salary_estimate_min = ?, salary_estimate_max = ?,
                                   score = ?
                   WHERE id = ?""",
                (job.role_family, job.years_required, job.onsite_days_per_week,
                 job.score_growth, job.score_passion, job.score_stack,
                 job.score_money, job.score_housing, job.summary,
                 json.dumps(job.risks), job.summary_en,
                 json.dumps(job.risks_en), job.language_required,
                 job.seniority_fit, json.dumps(job.missing_skills),
                 job.net_delta_eur, job.housing_difficulty, job.housing_note,
                 job.salary_min, job.salary_max, job.currency,
                 int(job.salary_is_estimated), job.salary_confidence,
                 job.salary_estimate_min, job.salary_estimate_max,
                 job.score, job.id),
            )

    def update_facts(self, job: Job):
        """Writes what the neutral annotation (stage 1) has just read from the
        offer.

        The counterpart of `update_annotations` for the new path, with a
        deliberate difference: no score and no axis. Growth, stack and passion
        are judgements relative to a person; they live in `user_job_scores`.
        The old prompt's axes therefore stay on `jobs`, intact, and going back
        to the old path only needs `/rescore` to find them again.

        The salary is written for the same reason as in `update_annotations`:
        `apply_salary_estimate` only fills it if the offer did not publish one.
        """
        with self._conn() as conn:
            conn.execute(
                """UPDATE jobs SET role_family = ?, years_required = ?,
                                   onsite_days_per_week = ?, summary = ?,
                                   risks = ?, summary_en = ?, risks_en = ?,
                                   language_required = ?,
                                   sectors = ?, technologies = ?, esn = ?,
                                   salary_min = ?, salary_max = ?, currency = ?,
                                   salary_is_estimated = ?, salary_confidence = ?,
                                   salary_estimate_min = ?, salary_estimate_max = ?,
                                   net_delta_eur = ?, housing_difficulty = ?,
                                   housing_note = ?
                   WHERE id = ?""",
                (job.role_family, job.years_required, job.onsite_days_per_week,
                 job.summary, json.dumps(job.risks), job.summary_en,
                 json.dumps(job.risks_en), job.language_required,
                 None if job.sectors is None else json.dumps(job.sectors),
                 None if job.technologies is None else json.dumps(job.technologies),
                 None if job.esn is None else int(job.esn),
                 job.salary_min, job.salary_max, job.currency,
                 int(job.salary_is_estimated), job.salary_confidence,
                 job.salary_estimate_min, job.salary_estimate_max,
                 job.net_delta_eur, job.housing_difficulty, job.housing_note,
                 job.id),
            )

    def get_open_retained_jobs(self, *, visible_to: int | None = None) -> list[Job]:
        """The stock stages 2 and 3 judge: kept and still open.

        With no score condition, unlike `get_board`: this is where everyone's
        score is computed, so it cannot be its filter.

        An offer added by hand belongs to its author: it is in the stock only
        `visible_to` that account, never in the shared one.
        """
        owner = "added_by IS NULL" if visible_to is None \
            else "(added_by IS NULL OR added_by = ?)"
        with self._conn() as conn:
            rows = conn.execute(
                f"""SELECT * FROM jobs
                    WHERE filter_reason IS NULL AND {owner} AND {_STILL_OPEN}
                    ORDER BY first_seen DESC, id""",
                ((() if visible_to is None else (visible_to,))
                 + _still_open_params(listing_max_days=self._listing_max_days)),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def company_names(self, query: str, limit: int = 10) -> list[str]:
        """The kept stock's employers whose name contains `query`.

        The suggestions of the expectations form (liked, blocked companies):
        the most frequent first, then alphabetical. Case-insensitive for ASCII
        only: SQLite does not fold accents, and a missed suggestion does not
        prevent typing the name.
        """
        like_pattern = "%" + query.strip().replace("\\", "\\\\").replace("%", "\\%") \
            .replace("_", "\\_") + "%"
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT company, COUNT(*) AS n FROM jobs
                   WHERE filter_reason IS NULL AND company <> ''
                     AND company LIKE ? ESCAPE '\\'
                   GROUP BY company COLLATE NOCASE
                   ORDER BY n DESC, company COLLATE NOCASE
                   LIMIT ?""",
                (like_pattern, limit),
            ).fetchall()
        return [r["company"] for r in rows]

    # --- aggregates ----------------------------------------------------------

    def get_missing_skills(self, days: int = 90) -> tuple[list[tuple[str, int]], int]:
        """(skill, count) over retained postings, plus how many were counted.

        The count is returned alongside because a skill in 40 of 60 postings
        and the same skill in 40 of 900 call for opposite decisions.
        """
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT missing_skills FROM jobs
                   WHERE first_seen >= ? AND filter_reason IS NULL
                     AND missing_skills IS NOT NULL""",
                (since,),
            ).fetchall()

        counts: dict[str, int] = {}
        labels: dict[str, str] = {}
        considered = 0
        for row in rows:
            try:
                skills = json.loads(row["missing_skills"]) or []
            except (TypeError, ValueError):
                continue
            considered += 1
            # The same skill cited twice in an ad only counts once: we measure
            # ads, not mentions.
            unique = {str(s).strip().lower(): str(s).strip() for s in skills}
            for key, label in unique.items():
                if not key:
                    continue
                counts[key] = counts.get(key, 0) + 1
                labels.setdefault(key, label)

        ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        return [(labels[k], n) for k, n in ordered], considered

    def get_board_activity(self, days: int = 180) -> dict[str, dict[str, int]]:
        """Per board: postings retained, postings seen, and distinct cities.

        Keyed on the board slug rather than the company name, because the
        board slug is what config.yml lists and what has to be added or
        dropped from it.
        """
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT board,
                          COUNT(*) AS seen,
                          SUM(CASE WHEN filter_reason IS NULL THEN 1 ELSE 0 END)
                              AS retained,
                          COUNT(DISTINCT CASE WHEN filter_reason IS NULL
                                              THEN location END) AS cities
                   FROM jobs
                   WHERE first_seen >= ? AND board IS NOT NULL AND board != ''
                   GROUP BY board""",
                (since,),
            ).fetchall()
        return {
            r["board"]: {
                "seen": r["seen"],
                "retained": r["retained"] or 0,
                "cities": r["cities"] or 0,
            }
            for r in rows
        }

    def get_company_names(self, board: str, limit: int = 3) -> list[str]:
        """The company names already read on a board, to find it elsewhere."""
        if not board:
            return []
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT company, COUNT(*) AS n FROM jobs
                   WHERE board = ? AND company IS NOT NULL AND company != ''
                   GROUP BY company ORDER BY n DESC LIMIT ?""",
                (board, limit),
            ).fetchall()
        return [r["company"] for r in rows]

    # --- feedback ------------------------------------------------------------

    def record_feedback(self, job_id: str, vote: str,
                        reasons: Optional[list[str]] = None, *, user_id: int):
        """Records a verdict, and its reasons when there are some.

        `reasons=None` means "I am not saying anything about the reasons" and
        leaves those already entered in place: Telegram's 👎 button sends none,
        and it must not erase the board's. `reasons=[]` erases them explicitly.

        But this preservation only holds for a reconfirmation of the same
        verdict. A changing verdict leaves its reasons behind, even without
        explicit `reasons`: the vocabulary of reasons belongs to a verdict
        ("too far" justifies a refusal, not a yes), so going from down to up
        without new reasons erases the old ones rather than making the new
        verdict carry them.
        """
        payload = None if reasons is None else json.dumps(reasons)
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO feedback (user_id, job_id, vote, created_at, reasons)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(user_id, job_id) DO UPDATE SET
                       vote = excluded.vote,
                       created_at = excluded.created_at,
                       -- The thumb does not know the scale: leaving a rating
                       -- of 5 under a "down" vote would make the row lie.
                       -- A thumb that confirms the band (👍 on a 4) says
                       -- nothing new and keeps the rating.
                       rating = CASE WHEN feedback.vote = excluded.vote
                                     THEN feedback.rating ELSE NULL END,
                       reasons = CASE WHEN feedback.vote = excluded.vote
                                      THEN COALESCE(excluded.reasons, feedback.reasons)
                                      ELSE excluded.reasons END""",
                (user_id, job_id, vote, datetime.now(timezone.utc).isoformat(),
                 payload),
            )

    def record_rating(self, job_id: str, rating: int,
                      reasons: Optional[list[str]] = None,
                      comment: Optional[str] = None, *, user_id: int):
        """Sets a rating from 1 to 5, and what justifies it.

        `reasons=None` leaves the reasons in place, `[]` erases them — the same
        convention as `record_feedback`, and the same reservation: they only
        survive a rating change WITHIN THE SAME BAND. Going from 2 to 5 drops
        them, because "too far" does not justify a yes.

        `comment=None` leaves the sentence in place, `""` erases it. It
        survives any rating change: it is text written by hand, and a moving
        rating is no reason to lose it.

        The `vote` column gets the band. It stays the only thing the model's
        examples, the Workbench and /suivi read: the rating adds to the setup,
        it does not replace it.
        """
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO feedback
                       (user_id, job_id, vote, rating, reasons, comment, created_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(user_id, job_id) DO UPDATE SET
                       vote = excluded.vote,
                       rating = excluded.rating,
                       created_at = excluded.created_at,
                       reasons = CASE WHEN feedback.vote = excluded.vote
                                      THEN COALESCE(excluded.reasons, feedback.reasons)
                                      ELSE excluded.reasons END,
                       comment = CASE WHEN ? THEN excluded.comment
                                      ELSE feedback.comment END""",
                (user_id, job_id, band_of(rating), rating,
                 None if reasons is None else json.dumps(reasons),
                 comment or None,
                 datetime.now(timezone.utc).isoformat(),
                 comment is not None),
            )

    def get_feedback(self, job_id: str, *, user_id: int) -> Verdict:
        """The verdict given on this offer, empty if it was never judged."""
        with self._conn() as conn:
            row = conn.execute(
                """SELECT vote, rating, reasons, comment
                   FROM feedback WHERE user_id = ? AND job_id = ?""",
                (user_id, job_id),
            ).fetchone()
        if row is None:
            return Verdict(None, None, [], None)
        return Verdict(
            row["rating"], row["vote"],
            json.loads(row["reasons"]) if row["reasons"] else [],
            row["comment"],
        )

    def clear_feedback(self, job_id: str, *, user_id: int):
        """Removes the verdict. Removing what does not exist is not an error:
        the page can replay a DELETE without having to know where it stands."""
        with self._conn() as conn:
            conn.execute("DELETE FROM feedback WHERE user_id = ? AND job_id = ?",
                         (user_id, job_id))

    # --- shortlist ------------------------------------------------------------

    def set_shortlisted(self, job_id: str, on: bool, *, user_id: int):
        """Puts an offer on this user's "to apply" list, or takes it off.

        Separate from the rating on purpose: a 4 says the offer is good, not
        that one will write to them. Idempotent both ways.
        """
        with self._conn() as conn:
            if on:
                conn.execute(
                    """INSERT OR IGNORE INTO shortlist (user_id, job_id, created_at)
                       VALUES (?, ?, ?)""",
                    (user_id, job_id, datetime.now(timezone.utc).isoformat()))
            else:
                conn.execute(
                    "DELETE FROM shortlist WHERE user_id = ? AND job_id = ?",
                    (user_id, job_id))

    def get_shortlist_ids(self, *, user_id: int) -> list[str]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT job_id FROM shortlist WHERE user_id = ? ORDER BY created_at",
                (user_id,)).fetchall()
        return [row["job_id"] for row in rows]

    def added_by(self, job_id: str) -> Optional[int]:
        """Who added this offer by hand, None for a collected one."""
        with self._conn() as conn:
            row = conn.execute("SELECT added_by FROM jobs WHERE id = ?",
                               (job_id,)).fetchone()
        return row["added_by"] if row else None

    # --- closed offers --------------------------------------------------------

    def set_closed(self, job_id: str, closed: bool, *, user_id: int) -> bool:
        """Marks an offer closed (gone, filled, expired), or open again.

        For everyone: an ad that is gone is gone for every reader. Closing
        keeps the first date and author; reopening clears both. Returns
        whether the offer exists.
        """
        with self._conn() as conn:
            if closed:
                cursor = conn.execute(
                    """UPDATE jobs SET closed_at = COALESCE(closed_at, ?),
                                       closed_by = COALESCE(closed_by, ?)
                       WHERE id = ?""",
                    (datetime.now(timezone.utc).isoformat(), user_id, job_id))
            else:
                cursor = conn.execute(
                    "UPDATE jobs SET closed_at = NULL, closed_by = NULL WHERE id = ?",
                    (job_id,))
        return cursor.rowcount > 0

    # --- duplicates reported by hand -----------------------------------------

    def _weight_for_keeping(self, conn, job_id: str) -> tuple:
        """What makes an offer the one to keep of a pair: what people already
        did on it, then the canonical source, then the elder."""
        applications = conn.execute(
            "SELECT COUNT(*) FROM applications WHERE job_id = ?",
            (job_id,)).fetchone()[0]
        touched = conn.execute(
            """SELECT (SELECT COUNT(*) FROM feedback WHERE job_id = ?)
                    + (SELECT COUNT(*) FROM shortlist WHERE job_id = ?)""",
            (job_id, job_id)).fetchone()[0]
        row = conn.execute("SELECT source, first_seen FROM jobs WHERE id = ?",
                           (job_id,)).fetchone()
        priority = SOURCE_PRIORITY.get(row["source"], 9)
        return applications, touched, -priority

    def report_duplicate(self, job_id: str, twin_id: str, *,
                         user_id: int) -> tuple[str, str]:
        """Two offers a reader says are the same: keeps one, hides the other.

        Returns (kept, hidden). The hidden one gets `duplicate:<kept>`, the
        same reason the cycle writes, so every list already leaves it out and
        the next collections skip it at `exists`. Raises ValueError when both
        carry an application: hiding one would make someone's follow-up
        vanish from their board.
        """
        if job_id == twin_id:
            raise ValueError("same offer")
        with self._conn() as conn:
            a = self._weight_for_keeping(conn, job_id)
            b = self._weight_for_keeping(conn, twin_id)
            if a[0] and b[0]:
                raise ValueError("both offers carry an application")
            if a == b:
                # Even: the elder stays, its id is the one people may have
                # shared or bookmarked.
                seen = dict(conn.execute(
                    "SELECT id, first_seen FROM jobs WHERE id IN (?, ?)",
                    (job_id, twin_id)).fetchall())
                first = seen.get(job_id) or ""
                second = seen.get(twin_id) or ""
                a_wins = first <= second
            else:
                a_wins = a > b
            kept, hidden = (job_id, twin_id) if a_wins else (twin_id, job_id)
            conn.execute(
                "UPDATE jobs SET filter_reason = ? WHERE id = ?",
                (f"duplicate:{kept}", hidden))
            conn.execute(
                """INSERT OR REPLACE INTO duplicate_reports
                       (job_id, twin_id, user_id, created_at)
                   VALUES (?, ?, ?, ?)""",
                (hidden, kept, user_id, datetime.now(timezone.utc).isoformat()))
            # A verdict given to the hidden twin follows it to the kept one
            # when the kept one has none: the reader judged the job, not the
            # URL.
            for table in ("feedback", "shortlist"):
                conn.execute(
                    f"""UPDATE OR IGNORE {table} SET job_id = ?
                        WHERE job_id = ?""", (kept, hidden))
        return kept, hidden

    def undo_duplicate(self, job_id: str) -> Optional[str]:
        """Shows again an offer hidden by a report. Returns the twin it was
        merged into, None when it was not hidden by hand."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT twin_id FROM duplicate_reports WHERE job_id = ?",
                (job_id,)).fetchone()
            if row is None:
                return None
            conn.execute(
                """UPDATE jobs SET filter_reason = NULL
                   WHERE id = ? AND filter_reason = ?""",
                (job_id, f"duplicate:{row['twin_id']}"))
            conn.execute("DELETE FROM duplicate_reports WHERE job_id = ?",
                         (job_id,))
        return row["twin_id"]

    def duplicate_report_companies(self) -> list[tuple[str, str]]:
        """(hidden company, kept company) of every report, for the detection
        to learn which spellings name one employer."""
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT h.company AS hidden, k.company AS kept
                   FROM duplicate_reports r
                   JOIN jobs h ON h.id = r.job_id
                   JOIN jobs k ON k.id = r.twin_id""").fetchall()
        return [(row["hidden"] or "", row["kept"] or "") for row in rows]

    def get_feedback_examples(self, limit: int = 10, *,
                              with_context: bool = False, user_id: int):
        """Return (liked, disliked) jobs, most recent first."""
        def _fetch(vote: str) -> list[Job]:
            with self._conn() as conn:
                rows = conn.execute(
                    """SELECT j.*, f.rating AS feedback_rating,
                              f.reasons AS feedback_reasons,
                              f.comment AS feedback_comment FROM jobs j
                       JOIN feedback f ON f.job_id = j.id
                       WHERE f.vote = ? AND f.user_id = ?
                       ORDER BY f.created_at DESC LIMIT ?""",
                    (vote, user_id, limit),
                ).fetchall()
            jobs = [self._row_to_job(r) for r in rows]
            if not with_context:
                return jobs
            return [FeedbackExample(job, Verdict(
                row["feedback_rating"], vote,
                json.loads(row["feedback_reasons"] or "[]"),
                row["feedback_comment"],
            )) for job, row in zip(jobs, rows)]

        return _fetch("up"), _fetch("down")

    # --- applications --------------------------------------------------------

    def record_application(self, job_id: str, letter_path: str, *,
                           user_id: int, source: str = "telegram"):
        """A file has just been generated. The status already reached is kept.

        Generating a letter again for an offer already applied to must not make
        it fall back to "prepared": it is the only place where the progress
        could be lost silently. The history gets a "prepared" line only when
        the row is born.
        """
        now = datetime.now(timezone.utc).isoformat()
        with self._conn() as conn:
            existed = conn.execute(
                "SELECT 1 FROM applications WHERE user_id = ? AND job_id = ?",
                (user_id, job_id)).fetchone() is not None
            conn.execute(
                """INSERT INTO applications
                       (user_id, job_id, generated_at, letter_path, status,
                        status_at)
                   VALUES (?,?,?,?,'prepared',?)
                   ON CONFLICT(user_id, job_id) DO UPDATE SET
                       generated_at = excluded.generated_at,
                       letter_path = excluded.letter_path""",
                (user_id, job_id, now, letter_path, now),
            )
            if not existed:
                self._log_application(conn, user_id, job_id, "prepared",
                                      now, source)

    @staticmethod
    def _log_application(conn, user_id: int, job_id: str, status: str,
                         at: str, source: str) -> None:
        if source not in APPLICATION_SOURCES:
            raise ValueError(f"unknown application source: {source!r}")
        conn.execute(
            """INSERT INTO application_events
                   (user_id, job_id, status, at, source)
               VALUES (?,?,?,?,?)""",
            (user_id, job_id, status, at, source))

    # States of an application, from the prepared file to the signed offer.
    # The order is that of progression, and other places depend on it:
    # `_STATUS_RANK` and the CASE of the ORDER BY in `get_pipeline`; `APPLIED`
    # and `PIPELINE` in `src/desk/static/board.js`, which file as "applied"
    # everything past `prepared` except the exits; and, through `advances()`,
    # the "Applied" guard in `status_handler` (`src/desk/api.py`) and in the
    # bot's `sent:` callback (`src/bot.py`). Changing this list without
    # touching the others would make the monotony rule lie, disorder the
    # pipeline or show an advanced application on the board as not sent.
    APPLICATION_STATUSES = ("prepared", "sent", "acknowledged", "interview",
                            "answered", "offer", "accepted", "rejected",
                            "withdrawn")

    def set_application_status(self, job_id: str, status: str, *,
                               user_id: int, source: str = "web",
                               at: datetime | None = None):
        """Moves (or creates) an application to this state, and logs it.

        Creates the row if it does not exist: one can apply to an offer without
        having had a letter generated, and tracking must know it anyway.
        Writes unconditionally: the monotony rule belongs to the callers that
        need it (email, the "Applied" button), a correction made by hand must
        be able to move back.

        Sending (or an acknowledgement) sets the follow-up date `FOLLOW_UP_DAYS`
        later; any other move clears it, the ball being then elsewhere. `at`
        dates the move in the past ("sent on Monday"), defaults to now.
        """
        if status not in self.APPLICATION_STATUSES:
            raise ValueError(lazy("unknown status: {value}", value=repr(status)))
        moment = at or datetime.now(timezone.utc)
        now = moment.isoformat()
        follow_up = ((moment + timedelta(days=FOLLOW_UP_DAYS)).date().isoformat()
                     if status in ("sent", "acknowledged") else None)
        with self._conn() as conn:
            current = conn.execute(
                "SELECT status FROM applications WHERE user_id = ? AND job_id = ?",
                (user_id, job_id)).fetchone()
            conn.execute(
                """INSERT INTO applications
                       (user_id, job_id, generated_at, letter_path, status,
                        status_at, follow_up_at)
                   VALUES (?,?,?,NULL,?,?,?)
                   ON CONFLICT(user_id, job_id) DO UPDATE SET
                       status = excluded.status, status_at = excluded.status_at,
                       follow_up_at = excluded.follow_up_at""",
                (user_id, job_id, now, status, now, follow_up),
            )
            # A replayed click logs nothing: the history says what moved.
            if current is None or current["status"] != status:
                self._log_application(conn, user_id, job_id, status, now,
                                      source)
                # A new step starts the reminders over: an acknowledgement
                # is followed up a week later, whatever came before it.
                conn.execute(
                    "UPDATE applications SET follow_ups_done = 0 "
                    "WHERE user_id = ? AND job_id = ?", (user_id, job_id))

    def set_application_channel(self, job_id: str, channel: str | None, *,
                                user_id: int) -> bool:
        """How one applied (`opportunities.CHANNELS`). False if no application."""
        with self._conn() as conn:
            cursor = conn.execute(
                "UPDATE applications SET channel = ? "
                "WHERE user_id = ? AND job_id = ?", (channel, user_id, job_id))
            return cursor.rowcount > 0

    def set_follow_up(self, job_id: str, day: str | None, *, user_id: int) -> bool:
        """Moves (or clears) the reminder date. False if no application."""
        with self._conn() as conn:
            cursor = conn.execute(
                "UPDATE applications SET follow_up_at = ? "
                "WHERE user_id = ? AND job_id = ?", (day, user_id, job_id))
            return cursor.rowcount > 0

    def record_follow_up(self, job_id: str, next_day: str | None, *,
                         user_id: int) -> bool:
        """A reminder was sent: one more counted, the next one on `next_day`
        (None: no more asked). False if no application."""
        with self._conn() as conn:
            cursor = conn.execute(
                "UPDATE applications SET follow_up_at = ?, "
                "follow_ups_done = follow_ups_done + 1 "
                "WHERE user_id = ? AND job_id = ?", (next_day, user_id, job_id))
            return cursor.rowcount > 0

    def set_interview(self, job_id: str, at: str | None, place: str | None, *,
                      user_id: int) -> bool:
        """The next interview's instant (UTC ISO) and place, or None to
        clear. False if no application."""
        with self._conn() as conn:
            cursor = conn.execute(
                "UPDATE applications SET interview_at = ?, interview_place = ? "
                "WHERE user_id = ? AND job_id = ?",
                (at, place if at else None, user_id, job_id))
            return cursor.rowcount > 0

    def get_rounds(self, job_id: str, *, user_id: int) -> list[dict] | None:
        """The interview rounds (`src/rounds.py`), None if no application."""
        with self._conn() as conn:
            row = conn.execute("SELECT rounds FROM applications WHERE user_id = ? AND job_id = ?",
                               (user_id, job_id)).fetchone()
        if row is None:
            return None
        try:
            return json.loads(row["rounds"]) if row["rounds"] else []
        except ValueError:
            return []

    def set_rounds(self, job_id: str, rounds: list[dict], *, user_id: int) -> bool:
        """Writes the rounds (already normalised) and mirrors the next dated
        one into `interview_at` when any round carries a date. False if no
        application."""
        from src.rounds import next_interview
        dated = any(r.get("at") for r in rounds)
        with self._conn() as conn:
            cursor = conn.execute(
                "UPDATE applications SET rounds = ? WHERE user_id = ? AND job_id = ?",
                (json.dumps(rounds, ensure_ascii=False), user_id, job_id))
            if cursor.rowcount and dated:
                conn.execute("UPDATE applications SET interview_at = ? "
                             "WHERE user_id = ? AND job_id = ?",
                             (next_interview(rounds), user_id, job_id))
            return cursor.rowcount > 0

    def get_rounds_map(self, *, user_id: int) -> dict[str, list]:
        """job id -> rounds, for the applications that have some."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT job_id, rounds FROM applications WHERE user_id = ? "
                "AND rounds IS NOT NULL AND rounds != '[]'", (user_id,)).fetchall()
        out = {}
        for row in rows:
            try:
                out[row["job_id"]] = json.loads(row["rounds"])
            except ValueError:
                continue
        return out

    def get_interviews(self, *, user_id: int, since: str = "") -> list[dict]:
        """The planned interviews from `since` (UTC ISO), soonest first."""
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT a.job_id AS job_id, a.interview_at AS interview_at,
                          a.interview_place AS interview_place,
                          a.status AS status, j.company AS company,
                          j.title AS title, j.url AS url
                   FROM applications a JOIN jobs j ON j.id = a.job_id
                   WHERE a.user_id = ? AND a.interview_at IS NOT NULL
                     AND a.interview_at >= ?
                   ORDER BY a.interview_at""", (user_id, since)).fetchall()
        return [dict(r) for r in rows]

    def get_reminders(self, *, user_id: int) -> list[dict]:
        """The applications with a reminder date: when it falls, how many
        were already sent, and the day the application left (its first
        "sent", else its last move)."""
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT a.job_id AS job_id, a.follow_up_at AS due,
                          a.follow_ups_done AS done, a.status AS status,
                          COALESCE((SELECT MIN(e.at) FROM application_events e
                                    WHERE e.user_id = a.user_id
                                      AND e.job_id = a.job_id
                                      AND e.status = 'sent'),
                                   a.status_at) AS sent_at
                   FROM applications a
                   WHERE a.user_id = ? AND a.follow_up_at IS NOT NULL""",
                (user_id,)).fetchall()
        return [dict(r) for r in rows]

    def get_application(self, job_id: str, *, user_id: int) -> dict | None:
        """The application and its history, oldest move first."""
        with self._conn() as conn:
            row = conn.execute(
                """SELECT status, status_at, generated_at, letter_path,
                          follow_up_at, channel, follow_ups_done,
                          interview_at, interview_place
                   FROM applications WHERE user_id = ? AND job_id = ?""",
                (user_id, job_id)).fetchone()
            if row is None:
                return None
            events = conn.execute(
                """SELECT status, at, source FROM application_events
                   WHERE user_id = ? AND job_id = ? ORDER BY at, id""",
                (user_id, job_id)).fetchall()
        return {**dict(row), "events": [dict(e) for e in events]}

    def get_follow_ups(self, *, user_id: int) -> dict[str, str]:
        """job id -> reminder date, for the applications that have one."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT job_id, follow_up_at FROM applications "
                "WHERE user_id = ? AND follow_up_at IS NOT NULL",
                (user_id,)).fetchall()
        return {r["job_id"]: r["follow_up_at"] for r in rows}

    def get_application_events(self, *, user_id: int,
                               since: str | None = None) -> list[dict]:
        """Every logged move of this account, oldest first."""
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT job_id, status, at, source FROM application_events
                   WHERE user_id = ? AND at >= ? ORDER BY at, id""",
                (user_id, since or "")).fetchall()
        return [dict(r) for r in rows]

    def get_pipeline(self, *, user_id: int) -> list[tuple[Job, str, datetime | None]]:
        """(offer, status, status date) for everything under way.

        It is the one thing the tool could not say: it found offers and
        generated letters, then nothing said which one had been sent nor for
        how long it had been waiting for a reply.
        """
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT j.*, a.status AS app_status, a.status_at AS app_status_at
                   FROM applications a JOIN jobs j ON j.id = a.job_id
                   WHERE a.user_id = ?
                   ORDER BY CASE a.status
                                WHEN 'prepared' THEN 0
                                WHEN 'sent' THEN 1
                                WHEN 'acknowledged' THEN 2
                                WHEN 'interview' THEN 3
                                WHEN 'answered' THEN 4
                                WHEN 'offer' THEN 5
                                WHEN 'accepted' THEN 6
                                ELSE 7
                            END,
                            a.status_at ASC""",
                (user_id,),
            ).fetchall()
        return [
            (
                self._row_to_job(r),
                r["app_status"] or "prepared",
                datetime.fromisoformat(r["app_status_at"]) if r["app_status_at"] else None,
            )
            for r in rows
        ]

    def get_application_status(self, job_id: str, *, user_id: int) -> str | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT status FROM applications WHERE user_id = ? AND job_id = ?",
                (user_id, job_id),
            ).fetchone()
        return row["status"] if row else None

    # --- mails ---------------------------------------------------------------

    def record_email_event(self, message_id: str, thread_id: str,
                           received_at: datetime, sender: str, subject: str,
                           job_id: str | None = None, intent: str | None = None,
                           confidence: str | None = None,
                           applied: bool = False,
                           decided_at: datetime | None = None, *,
                           user_id: int):
        """Records an email read, or completes what is known about it.

        An UPSERT and not an INSERT: an email recorded without an intent —
        because the model did not answer — must be classifiable at the next
        cycle without losing its row. The primary key (`user_id`, `message_id`)
        guarantees it never produces two rows, whatever the number of restarts
        — and that a Gmail id, specific to one mailbox, never collides with its
        namesake in another.

        `decided_at` and `applied` never move back on a new recording: a
        decision made is not undone because the email goes through the reading
        again without these two arguments — otherwise an already settled
        proposal would become pending again and be asked to the user again.
        """
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO email_events
                       (user_id, message_id, thread_id, received_at, sender,
                        subject, job_id, intent, confidence, applied, decided_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(user_id, message_id) DO UPDATE SET
                       job_id = excluded.job_id,
                       intent = excluded.intent,
                       confidence = excluded.confidence,
                       applied = MAX(email_events.applied, excluded.applied),
                       decided_at = COALESCE(excluded.decided_at,
                                              email_events.decided_at)""",
                (user_id, message_id, thread_id, received_at.isoformat(), sender,
                 subject, job_id, intent, confidence, 1 if applied else 0,
                 decided_at.isoformat() if decided_at else None),
            )

    def get_email_event(self, message_id: str, *, user_id: int) -> dict | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM email_events WHERE user_id = ? AND message_id = ?",
                (user_id, message_id),
            ).fetchone()
        return dict(row) if row else None

    def mark_email_decided(self, message_id: str, applied: bool, *, user_id: int):
        """Closes an event: the question got its answer.

        `decided_at` is what tells a pending proposal from a settled one —
        including one settled by a no, which writes no status but must not be
        asked again.

        `applied` never moves back, the same invariant as in
        `record_email_event` and for the same reason: a status set was set, and
        a second press on an old button must not make the row say the opposite
        of what happened.
        """
        with self._conn() as conn:
            conn.execute(
                "UPDATE email_events SET applied = MAX(applied, ?), "
                "decided_at = ? WHERE user_id = ? AND message_id = ?",
                (1 if applied else 0,
                 datetime.now(timezone.utc).isoformat(), user_id, message_id),
            )

    def search_job_ids(self, text: str, *, user_id: int,
                       limit: int = 2000) -> list[str]:
        """The offers whose summary or technologies hold `text`.

        The board filters the title, company and place itself, on the rows it
        already holds; the summary and the technologies stay on the server,
        where they would otherwise triple the list's weight. The page unions
        both. An offer added by another account is never returned, as on
        the board. `LIKE` is case-blind for ASCII only, which the page
        accepts: technology names are ASCII.
        """
        needle = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with self._conn() as conn:
            rows = conn.execute(
                r"""SELECT id FROM jobs
                    WHERE (summary LIKE ? ESCAPE '\' OR summary_en LIKE ? ESCAPE '\'
                           OR technologies LIKE ? ESCAPE '\')
                      AND (added_by IS NULL OR added_by = ?)
                    LIMIT ?""",
                (needle, needle, needle, user_id, limit),
            ).fetchall()
        return [row["id"] for row in rows]

    def get_company_jobs(self, needle: str, *, user_id: int, limit: int = 500
                         ) -> list[tuple[Job, Verdict, Optional[str], bool]]:
        """(offer, verdict, status, still open) for the offers whose company
        name holds `needle`, open or not: the company page's raw material.

        The caller compares the names word by word (`employers.tokens`):
        `LIKE` only narrows the scan. Offers the filters set aside are left
        out unless this account rated or applied to them; an offer added by
        another account never shows.
        """
        like = "%" + needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with self._conn() as conn:
            rows = conn.execute(
                f"""SELECT jobs.*, f.vote AS vote, f.reasons AS reasons,
                           f.rating AS rating, f.comment AS comment,
                           a.status AS status,
                           CASE WHEN {_STILL_OPEN} THEN 1 ELSE 0 END AS still_open
                    FROM jobs
                    LEFT JOIN feedback f
                           ON f.job_id = jobs.id AND f.user_id = ?
                    LEFT JOIN applications a
                           ON a.job_id = jobs.id AND a.user_id = ?
                    WHERE jobs.company LIKE ? ESCAPE '\\'
                      AND (jobs.added_by IS NULL OR jobs.added_by = ?)
                      AND (filter_reason IS NULL OR f.job_id IS NOT NULL
                           OR a.job_id IS NOT NULL)
                    ORDER BY jobs.last_seen DESC, jobs.id
                    LIMIT ?""",
                (*_still_open_params(listing_max_days=self._listing_max_days),
                 user_id, user_id, like, user_id, limit),
            ).fetchall()
        return [
            (self._row_to_job(row),
             Verdict(row["rating"], row["vote"],
                     json.loads(row["reasons"]) if row["reasons"] else [],
                     row["comment"]),
             row["status"], bool(row["still_open"]))
            for row in rows
        ]

    def get_pending_mail_ids(self, *, user_id: int) -> list[str]:
        """Offer ids (`job_id`), not email ids (`message_id`): it is the offers
        that await a confirmation coming from an email, not the emails
        themselves — not to be passed as is to `get_email_event` or
        `mark_email_decided`, which expect a `message_id` and would not fail
        loudly on the wrong type.

        `other` is excluded: it is recorded and proposes nothing.
        """
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT DISTINCT job_id FROM email_events
                   WHERE user_id = ?
                     AND job_id IS NOT NULL
                     AND decided_at IS NULL
                     AND applied = 0
                     AND intent IS NOT NULL
                     AND intent != 'other'""", (user_id,)
            ).fetchall()
        return [row["job_id"] for row in rows]

    def get_pending_mail_proposals(self, limit: int = 20, *,
                                   user_id: int) -> list[dict]:
        """The questions coming from an email, still unanswered.

        The same selection as `get_pending_mail_ids` — `decided_at IS NULL` is
        what makes a question still open — but with what is needed to ask it
        again: the offer is joined so that the message names the application it
        is about. Without it, a lost notification leaves a chip on the board
        and no place left to answer, Telegram's keyboard being the only one.
        """
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT e.message_id, e.job_id, e.intent, e.subject,
                          e.sender, j.title, j.company
                   FROM email_events e JOIN jobs j ON j.id = e.job_id
                   WHERE e.user_id = ?
                     AND e.job_id IS NOT NULL
                     AND e.decided_at IS NULL
                     AND e.applied = 0
                     AND e.intent IS NOT NULL
                     AND e.intent != 'other'
                   ORDER BY e.received_at DESC
                   LIMIT ?""",
                (user_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_email_events_since(self, hours: int = 24, *,
                               user_id: int) -> list[dict]:
        """The emails read in the window, most recent first."""
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM email_events WHERE user_id = ? AND received_at >= ? "
                "ORDER BY received_at DESC",
                (user_id, since),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_email_events_decided_since(self, hours: int = 24, *,
                                       user_id: int) -> list[dict]:
        """The emails settled in the window, most recent first.

        On `decided_at` and not on `received_at`: it is what the morning recap
        reads, which must say what moved since the previous one. An email
        received before it but handled after — arrived at 7:30 and read at
        8:30, caught up after a pause or an outage, or read within the three
        days of the first start — would otherwise fall between two recaps, and
        a status set on its own would never be told.
        """
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM email_events WHERE user_id = ? AND decided_at >= ? "
                "ORDER BY received_at DESC",
                (user_id, since),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_unmatched_emails(self, limit: int = 50, days: int | None = None, *,
                             user_id: int) -> list[dict]:
        """The emails no application claimed.

        It is the trace that will tell which senders the query is missing: a
        relevant email from an unexpected domain, whose company is not named,
        is missed by construction — one must at least be able to see it
        afterwards.

        `days` bounds the window, because this trace serves to correct a
        configuration: once the domain is added to `mail.senders`, the orphans
        from before the correction would otherwise keep claiming work already
        done, and drown those still to handle.
        """
        clauses = ["user_id = ?", "job_id IS NULL"]
        params: list = [user_id]
        if days is not None:
            clauses.append("received_at >= ?")
            params.append(
                (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
            )
        params.append(limit)
        with self._conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM email_events WHERE {' AND '.join(clauses)} "
                "ORDER BY received_at DESC LIMIT ?",
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_open_applications(self, *, user_id: int) -> list[dict]:
        """The applications still alive, the most recently moved first.

        Used to build the Gmail query, which cannot name everyone: the last
        moved ones are those awaiting a reply.
        """
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT a.job_id AS job_id, j.company AS company,
                          j.title AS title, a.status AS status,
                          a.status_at AS status_at
                   FROM applications a JOIN jobs j ON j.id = a.job_id
                   WHERE a.user_id = ?
                     AND a.status NOT IN ('rejected', 'withdrawn', 'accepted')
                   ORDER BY a.status_at DESC""",
                (user_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_mail_candidates(self, *, user_id: int) -> list[dict]:
        """The offers an email can attach to.

        Two populations: open applications, and still open offers that have no
        application row. The second is what fills the tracking when one applies
        from one's phone without going through the board — the email then
        creates the missing row.

        Rejected ones are excluded: their story is over, and keeping them would
        only add namesakes to tell apart.
        """
        with self._conn() as conn:
            rows = conn.execute(
                f"""SELECT jobs.id AS job_id, jobs.company AS company,
                           jobs.title AS title, a.status AS status,
                           a.status_at AS status_at
                    FROM jobs
                    LEFT JOIN applications a
                           ON a.job_id = jobs.id AND a.user_id = ?
                    WHERE jobs.filter_reason IS NULL
                      AND (jobs.added_by IS NULL OR jobs.added_by = ?)
                      AND (a.job_id IS NOT NULL OR {_STILL_OPEN})
                      AND (a.status IS NULL OR a.status NOT IN
                           ('rejected', 'withdrawn', 'accepted'))
                    ORDER BY COALESCE(a.status_at, jobs.first_seen) DESC""",
                (user_id, user_id,
                 *_still_open_params(listing_max_days=self._listing_max_days)),
            ).fetchall()
        return [dict(row) for row in rows]

    # --- outreach ------------------------------------------------------------

    @staticmethod
    def _outreach_now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def create_outreach_account(
        self, *, user_id: int, name: str, city: str | None, lane: str,
        segment: str, priority: str, tier: str | None = None,
        status: str = "a_rechercher", reason: str | None = None,
        source_url: str | None = None, verified_at: str | None = None,
    ) -> dict:
        now = self._outreach_now()
        values = (
            user_id, name.strip(), city.strip() if city else None, lane,
            segment, tier, priority, status, reason, source_url, verified_at,
            now, now,
        )
        with self._conn() as conn:
            cursor = conn.execute("""
                INSERT INTO outreach_accounts
                    (user_id, name, city, lane, segment, tier, priority, status,
                     reason, source_url, verified_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, values)
            account_id = cursor.lastrowid
        return self.get_outreach_account(account_id, user_id=user_id,
                                         include_related=False)

    def list_outreach_accounts(
        self, *, user_id: int, lane: str | None = None,
        segment: str | None = None, priority: str | None = None,
        status: str | None = None, city: str | None = None,
    ) -> list[dict]:
        clauses = ["user_id = ?"]
        params: list = [user_id]
        for column, value in (
            ("lane", lane), ("segment", segment), ("priority", priority),
            ("status", status),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        if city:
            clauses.append("lower(city) LIKE ?")
            params.append(f"%{city.strip().lower()}%")
        where = " WHERE " + " AND ".join(clauses)
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM outreach_accounts" + where +
                " ORDER BY CASE priority WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 "
                "ELSE 2 END, next_action_at IS NULL, next_action_at, name",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def get_outreach_account(
        self, account_id: int, *, user_id: int, include_related: bool = True,
    ) -> dict | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM outreach_accounts WHERE id = ? AND user_id = ?",
                (account_id, user_id),
            ).fetchone()
            if row is None:
                return None
            account = dict(row)
            if include_related:
                account["contacts"] = [dict(item) for item in conn.execute(
                    """SELECT * FROM outreach_contacts
                       WHERE account_id = ? ORDER BY full_name""",
                    (account_id,),
                ).fetchall()]
                account["actions"] = [dict(item) for item in conn.execute(
                    """SELECT * FROM outreach_actions
                       WHERE account_id = ?
                       ORDER BY CASE state WHEN 'planned' THEN 0 ELSE 1 END,
                                coalesce(due_at, occurred_at, created_at), id""",
                    (account_id,),
                ).fetchall()]
        return account

    def update_outreach_account(self, account_id: int, *, user_id: int,
                                **changes) -> dict | None:
        allowed = {
            "name", "city", "lane", "segment", "tier", "priority", "status",
            "reason", "source_url", "verified_at",
        }
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(lazy("unknown account fields: {fields}",
                                  fields=sorted(unknown)))
        current = self.get_outreach_account(account_id, user_id=user_id,
                                            include_related=False)
        if current is None:
            return None
        if "name" in changes:
            changes["name"] = changes["name"].strip()
        if "city" in changes and changes["city"]:
            changes["city"] = changes["city"].strip()

        target_status = changes.get("status", current["status"])
        if target_status in _OUTREACH_NEEDS_NEXT_ACTION:
            with self._conn() as conn:
                pending = conn.execute(
                    """SELECT 1 FROM outreach_actions
                       WHERE account_id = ? AND state = 'planned'
                         AND due_at IS NOT NULL LIMIT 1""",
                    (account_id,),
                ).fetchone()
            if pending is None:
                raise ValueError(lazy(
                    "a planned next action is required before this status"))

        if changes:
            changes["updated_at"] = self._outreach_now()
            assignments = ", ".join(f"{key} = ?" for key in changes)
            with self._conn() as conn:
                conn.execute(
                    f"UPDATE outreach_accounts SET {assignments} "
                    "WHERE id = ? AND user_id = ?",
                    (*changes.values(), account_id, user_id),
                )
        return self.get_outreach_account(account_id, user_id=user_id,
                                         include_related=False)

    def delete_outreach_account(self, account_id: int, *, user_id: int) -> bool:
        with self._conn() as conn:
            cursor = conn.execute(
                "DELETE FROM outreach_accounts WHERE id = ? AND user_id = ?",
                (account_id, user_id),
            )
        return cursor.rowcount > 0

    def _require_outreach_account(self, account_id: int, *, user_id: int) -> None:
        """A contact or an action only attaches to one's own account.

        `user_id` as a keyword without a default, like the section's nine
        public methods: it is the security guard of two write paths, swapping
        arguments is no more allowed there than elsewhere. A `SELECT 1` is
        enough: only existence matters, not the row (`get_outreach_account`
        would do a `SELECT *` for nothing).
        """
        with self._conn() as conn:
            exists = conn.execute(
                "SELECT 1 FROM outreach_accounts WHERE id = ? AND user_id = ?",
                (account_id, user_id),
            ).fetchone()
        if exists is None:
            raise LookupError(lazy("unknown prospecting account"))

    def create_outreach_contact(
        self, *, user_id: int, account_id: int, full_name: str,
        contact_kind: str, role: str | None = None,
        linkedin_url: str | None = None, public_email: str | None = None,
        source_url: str | None = None, intro_via: str | None = None,
        verified_at: str | None = None, notes: str | None = None,
    ) -> dict:
        self._require_outreach_account(account_id, user_id=user_id)
        now = self._outreach_now()
        with self._conn() as conn:
            cursor = conn.execute("""
                INSERT INTO outreach_contacts
                    (account_id, full_name, role, contact_kind, linkedin_url,
                     public_email, source_url, intro_via, verified_at, notes,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                account_id, full_name.strip(), role, contact_kind, linkedin_url,
                public_email, source_url, intro_via, verified_at, notes, now, now,
            ))
            row = conn.execute(
                "SELECT * FROM outreach_contacts WHERE id = ?",
                (cursor.lastrowid,),
            ).fetchone()
        return dict(row)

    def create_outreach_action(
        self, *, user_id: int, account_id: int, action_type: str, state: str,
        contact_id: int | None = None, job_id: str | None = None,
        prospect_urn: str | None = None, due_at: str | None = None,
        occurred_at: str | None = None, draft: str | None = None,
        note: str | None = None, result: str | None = None,
    ) -> dict:
        self._require_outreach_account(account_id, user_id=user_id)
        if contact_id is not None:
            with self._conn() as conn:
                contact = conn.execute(
                    """SELECT 1 FROM outreach_contacts
                       WHERE id = ? AND account_id = ?""",
                    (contact_id, account_id),
                ).fetchone()
            if contact is None:
                raise ValueError(lazy(
                    "this contact does not belong to the account"))
        now = self._outreach_now()
        with self._conn() as conn:
            cursor = conn.execute("""
                INSERT INTO outreach_actions
                    (account_id, contact_id, job_id, prospect_urn, action_type,
                     state, due_at, occurred_at, draft, note, result,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                account_id, contact_id, job_id, prospect_urn, action_type, state,
                due_at, occurred_at, draft, note, result, now, now,
            ))
            action_id = cursor.lastrowid
        self._refresh_outreach_next_action(account_id)
        return self.get_outreach_action(action_id, user_id=user_id)

    def get_outreach_action(self, action_id: int, *, user_id: int) -> dict | None:
        with self._conn() as conn:
            row = conn.execute(
                """SELECT a.* FROM outreach_actions a
                   JOIN outreach_accounts c ON c.id = a.account_id
                   WHERE a.id = ? AND c.user_id = ?""",
                (action_id, user_id),
            ).fetchone()
        return dict(row) if row else None

    def update_outreach_action(self, action_id: int, *, user_id: int,
                               **changes) -> dict | None:
        allowed = {"state", "due_at", "occurred_at", "draft", "note", "result"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(lazy("unknown action fields: {fields}",
                                  fields=sorted(unknown)))
        current = self.get_outreach_action(action_id, user_id=user_id)
        if current is None:
            return None
        merged = {**current, **changes}
        if merged["state"] == "planned" and not merged["due_at"]:
            raise ValueError(lazy("a planned action needs a due date"))
        if merged["state"] == "done" and not merged["occurred_at"]:
            raise ValueError(lazy("a finished action needs a completion date"))
        if changes:
            changes["updated_at"] = self._outreach_now()
            assignments = ", ".join(f"{key} = ?" for key in changes)
            # No `AND user_id = ?` here, unlike `update_outreach_account`:
            # `current` (above) has already proved ownership through
            # `get_outreach_action`'s join, and `outreach_actions` has no
            # `user_id` column to compare anyway -- only its account has one.
            # Batch 1 review: no exploitable scenario found, a deliberate
            # choice rather than a fix.
            with self._conn() as conn:
                conn.execute(
                    f"UPDATE outreach_actions SET {assignments} WHERE id = ?",
                    (*changes.values(), action_id),
                )
        self._refresh_outreach_next_action(current["account_id"])
        return self.get_outreach_action(action_id, user_id=user_id)

    def _refresh_outreach_next_action(self, account_id: int) -> None:
        with self._conn() as conn:
            row = conn.execute("""
                SELECT min(due_at) AS due_at FROM outreach_actions
                WHERE account_id = ? AND state = 'planned' AND due_at IS NOT NULL
            """, (account_id,)).fetchone()
            conn.execute("""
                UPDATE outreach_accounts
                SET next_action_at = ?, updated_at = ? WHERE id = ?
            """, (row["due_at"], self._outreach_now(), account_id))

    # --- state ---------------------------------------------------------------

    def get_state(self, key: str, default: str = "") -> str:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT value FROM state WHERE key = ?", (key,)
            ).fetchone()
        return row["value"] if row else default

    def set_state(self, key: str, value: str):
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO state (key, value) VALUES (?,?)
                   ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
                (key, value),
            )

    # --- mapping -------------------------------------------------------------

    def _row_to_job(self, row: sqlite3.Row) -> Job:
        job = Job(
            source=row["source"], url=row["url"], title=row["title"] or "",
            company=row["company"] or "", location=row["location"] or "",
            country=row["country"], description=row["description"] or "",
            posted_at=(
                datetime.fromisoformat(row["posted_at"]) if row["posted_at"] else None
            ),
            theme=row["theme"] or "data",
            board=row["board"] or "",
            remote=bool(row["remote"]),
            salary_min=row["salary_min"], salary_max=row["salary_max"],
            currency=row["currency"],
        )
        # The stored id is the truth: an offer added by hand carries one per
        # author, which `source + url` alone would not give back.
        job.id = row["id"]
        job.first_seen = datetime.fromisoformat(row["first_seen"])
        job.last_seen = datetime.fromisoformat(row["last_seen"])
        job.score = row["score"]
        job.score_growth = row["score_growth"]
        job.score_passion = row["score_passion"]
        job.score_stack = row["score_stack"]
        job.score_money = row["score_money"]
        job.summary = row["summary"]
        job.risks = json.loads(row["risks"]) if row["risks"] else []
        job.summary_en = row["summary_en"]
        job.risks_en = json.loads(row["risks_en"]) if row["risks_en"] else []
        job.also_in = json.loads(row["also_in"]) if row["also_in"] else []
        job.language_required = row["language_required"]
        job.net_delta_eur = row["net_delta_eur"]
        job.score_housing = row["score_housing"]
        job.salary_is_estimated = bool(row["salary_is_estimated"])
        job.salary_confidence = row["salary_confidence"]
        job.housing_difficulty = row["housing_difficulty"]
        job.housing_note = row["housing_note"]
        job.salary_estimate_min = row["salary_estimate_min"]
        job.salary_estimate_max = row["salary_estimate_max"]
        job.seniority_fit = row["seniority_fit"]
        job.missing_skills = (
            json.loads(row["missing_skills"]) if row["missing_skills"] else []
        )
        job.alerted = bool(row["alerted"])
        job.tjm_min = row["tjm_min"]
        job.tjm_max = row["tjm_max"]
        job.duration_months = row["duration_months"]
        # None stays None: a mission whose renewability is unknown is not a
        # non-renewable mission.
        job.renewable = (
            None if row["renewable"] is None else bool(row["renewable"])
        )
        job.description_partial = bool(row["description_partial"])
        job.tier = row["tier"] or "C"
        job.contract = row["contract"] or "permanent"
        job.work_mode = row["work_mode"]
        job.role_family = row["role_family"]
        job.years_required = row["years_required"]
        job.onsite_days_per_week = row["onsite_days_per_week"]
        # None stays None: that is what tells an offer not annotated yet from
        # an offer annotated with no sector or technology.
        job.sectors = (
            json.loads(row["sectors"]) if row["sectors"] is not None else None
        )
        job.technologies = (
            json.loads(row["technologies"])
            if row["technologies"] is not None else None
        )
        job.esn = None if row["esn"] is None else bool(row["esn"])
        return job
