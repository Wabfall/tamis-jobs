"""Schema upgrades, numbered, one transaction each.

`Database._init_schema` brings any database to the historical schema (CREATE
TABLE IF NOT EXISTS then added columns). What cannot be expressed that way — a
table recreated because its primary key changes — goes through here.

What has already run lives in the `schema_migrations` table, and not in `PRAGMA
user_version`: each batch of the multi-user project has its range of numbers
(batch 1: 1-9, batch 2: 10-19, ..., see the contract), and they arrive out of
order. With a mere maximum, shipping batch 6 (migration 51) before batch 3
(migration 20) would skip 20 forever. `apply_migrations` therefore applies, in
number order, all those missing from the register.

A migration must never call `executescript`: in autocommit mode, sqlite3
precedes it with a COMMIT, which would cut the transaction in two.
"""
import logging
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from typing import Callable

from src.pause import PAUSE_KEY
from src.users import (OWNER_PLACEHOLDER_NAME, OWNER_USER_ID, PLACEHOLDER_EMAIL,
                       UNUSABLE_PASSWORD, user_state_key)

logger = logging.getLogger(__name__)

Migration = tuple[int, str, Callable[[sqlite3.Connection], None]]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _violations(conn: sqlite3.Connection) -> list[tuple]:
    return list(conn.execute("PRAGMA foreign_key_check"))


def _table_rootpages(conn: sqlite3.Connection) -> dict[str, int]:
    """The rootpage of each table.

    A recreation (CREATE new / INSERT SELECT / DROP / RENAME, the form
    prescribed to change a primary key) gives it a new one: it is a new table,
    a new b-tree. A mere UPDATE/INSERT/DELETE in the existing table does not
    touch it. It is the signal that tells "the rowid no longer means anything
    for this table" (recreation) from "the rowid is still a reliable row
    identity there" (in-place change) -- checked by running it: on the 4-step
    pattern this repository follows (CREATE new before DROP old), the rootpage
    always changes, never by coincidental page reuse.
    """
    return dict(conn.execute(
        "SELECT name, rootpage FROM sqlite_master WHERE type = 'table'"))


def _new_violations(
        before_rows: list[tuple], before_pages: dict[str, int],
        after_rows: list[tuple], after_pages: dict[str, int]) -> set[tuple]:
    """The `foreign_key_check` violations that appeared between the two
    readings.

    For a table whose rootpage did not move, the rowid stays a reliable row
    identity: tuple by tuple comparison, (table, rowid, parent, fkid) -- the
    most precise. A healthy row broken by mistake is detected even if an
    unrelated pre-existing violation disappears at the same moment.

    For a recreated table (different rootpage), the rowid is recompacted and no
    longer means anything: comparison by (table, parent, fkid), counting
    occurrences. Less precise -- a healthy row broken exactly when a
    pre-existing violation of the same group disappears would stay invisible --
    but it is the only one that avoids refusing a recreation that broke nothing
    (the rowid changes for every row, broken or not, of a recreated table).
    """
    recreated = {name for name, page in after_pages.items()
                 if before_pages.get(name) != page}

    stable_before = {row for row in before_rows if row[0] not in recreated}
    stable_after = {row for row in after_rows if row[0] not in recreated}
    broken = stable_after - stable_before

    grouped_before = Counter(
        (t, p, f) for t, _r, p, f in before_rows if t in recreated)
    grouped_after = Counter(
        (t, p, f) for t, _r, p, f in after_rows if t in recreated)
    broken |= {(t, None, p, f) for (t, p, f), count in grouped_after.items()
               if count > grouped_before.get((t, p, f), 0)}
    return broken


def _register(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            number INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )""")


def applied_numbers(conn: sqlite3.Connection) -> set[int]:
    _register(conn)
    return {row[0] for row in conn.execute("SELECT number FROM schema_migrations")}


def _m1_accounts(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE
                CHECK (email = lower(email)),    -- toujours en minuscules
            display_name TEXT NOT NULL,
            password_hash TEXT NOT NULL,         -- argon2id
            is_admin INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            telegram_chat_id TEXT UNIQUE,
            llm_budget_eur_month REAL NOT NULL DEFAULT 2.0,
            created_at TEXT NOT NULL,
            last_login_at TEXT
        )""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,         -- sha256 of the cookie token
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            impersonator_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS one_time_tokens (
            token_hash TEXT PRIMARY KEY,
            purpose TEXT NOT NULL
                CHECK (purpose IN ('invite', 'reset', 'telegram')),
            email TEXT,
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT
        )""")
    conn.execute(
        """INSERT OR IGNORE INTO users
               (id, email, display_name, password_hash, is_admin, is_active,
                created_at)
           VALUES (?, ?, ?, ?, 1, 1, ?)""",
        (OWNER_USER_ID, PLACEHOLDER_EMAIL, OWNER_PLACEHOLDER_NAME, UNUSABLE_PASSWORD,
         _now()),
    )


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,)).fetchone() is not None


def _rebuild(conn: sqlite3.Connection, table: str, ddl: str,
             columns: tuple[str, ...], *, add_owner: bool) -> None:
    """Recreates `table` per `ddl` (which carries `{name}`), keeping its rows.

    `add_owner`: the new table has a `user_id` column, and every existing row
    is attached to account no. 1. The old table's indexes disappear with it:
    the caller recreates the ones needed.

    Missing table (new database, or a table so far created by another module):
    it is simply created.
    """
    if not _table_exists(conn, table):
        conn.execute(ddl.format(name=table))
        return
    conn.execute(ddl.format(name=f"{table}_new"))
    cols = ", ".join(columns)
    if add_owner:
        conn.execute(
            f"INSERT INTO {table}_new (user_id, {cols}) "
            f"SELECT ?, {cols} FROM {table}", (OWNER_USER_ID,))
    else:
        conn.execute(f"INSERT INTO {table}_new ({cols}) SELECT {cols} FROM {table}")
    conn.execute(f"DROP TABLE {table}")
    conn.execute(f"ALTER TABLE {table}_new RENAME TO {table}")


def _m2_opportunities(conn: sqlite3.Connection) -> None:
    _rebuild(conn, "opportunity_notes", """
        CREATE TABLE {name} (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind TEXT NOT NULL, target_id TEXT NOT NULL,
            criterion TEXT NOT NULL, verdict TEXT NOT NULL,
            note TEXT NOT NULL, source TEXT NOT NULL, observed_on TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (user_id, kind, target_id, criterion)
        )""", ("kind", "target_id", "criterion", "verdict", "note", "source",
               "observed_on", "updated_at"), add_owner=True)
    _rebuild(conn, "opportunity_events", """
        CREATE TABLE {name} (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind TEXT NOT NULL, target_id TEXT NOT NULL, stage TEXT NOT NULL,
            channel TEXT NOT NULL, note TEXT NOT NULL,
            occurred_on TEXT NOT NULL, created_at TEXT NOT NULL
        )""", ("id", "kind", "target_id", "stage", "channel", "note",
               "occurred_on", "created_at"), add_owner=True)
    conn.execute("""CREATE INDEX IF NOT EXISTS opportunity_events_target
                    ON opportunity_events(user_id, kind, target_id, occurred_on)""")


def _m3_outreach_accounts(conn: sqlite3.Connection) -> None:
    _rebuild(conn, "outreach_accounts", """
        CREATE TABLE {name} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL, city TEXT, lane TEXT NOT NULL,
            segment TEXT NOT NULL, tier TEXT, priority TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'a_rechercher', reason TEXT,
            source_url TEXT, verified_at TEXT, next_action_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""", ("id", "name", "city", "lane", "segment", "tier", "priority",
               "status", "reason", "source_url", "verified_at",
               "next_action_at", "created_at", "updated_at"), add_owner=True)
    # Same name as the historical index, which `_init_schema` creates with IF
    # NOT EXISTS on every opening: the name being taken, its old definition
    # (without user_id) never comes back.
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_outreach_account_identity
                    ON outreach_accounts(user_id, lower(name),
                                         lower(coalesce(city, '')))""")


def _m4_outreach_contacts(conn: sqlite3.Connection) -> None:
    # `linkedin_url` loses its global UNIQUE: B got a 409 on a profile A
    # follows, which told them that A follows it.
    _rebuild(conn, "outreach_contacts", """
        CREATE TABLE {name} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES outreach_accounts(id)
                ON DELETE CASCADE,
            full_name TEXT NOT NULL, role TEXT, contact_kind TEXT NOT NULL,
            linkedin_url TEXT, public_email TEXT, source_url TEXT,
            intro_via TEXT, verified_at TEXT, notes TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""", ("id", "account_id", "full_name", "role", "contact_kind",
               "linkedin_url", "public_email", "source_url", "intro_via",
               "verified_at", "notes", "created_at", "updated_at"),
        add_owner=False)
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_outreach_contacts_linkedin
                    ON outreach_contacts(account_id, linkedin_url)""")
    conn.execute("""CREATE INDEX IF NOT EXISTS idx_outreach_contacts_account
                    ON outreach_contacts(account_id)""")


def _m10_llm_usage(conn: sqlite3.Connection) -> None:
    """One row per model call; costs survive a deleted account."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS llm_usage (
            user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            at TEXT NOT NULL,
            purpose TEXT NOT NULL,
            input_tokens INTEGER,
            output_tokens INTEGER,
            cost_eur REAL
        )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_llm_usage_user_at "
                 "ON llm_usage(user_id, at)")


def _m11_admin_audit(conn: sqlite3.Connection) -> None:
    """Durable log of the administration's actions."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS admin_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at TEXT NOT NULL,
            actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            action TEXT NOT NULL,
            target_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            target_email TEXT,
            detail TEXT
        )""")


def _m5_email_events(conn: sqlite3.Connection) -> None:
    _rebuild(conn, "email_events", """
        CREATE TABLE {name} (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            message_id TEXT NOT NULL,
            thread_id TEXT, received_at TEXT NOT NULL, sender TEXT NOT NULL,
            subject TEXT NOT NULL, job_id TEXT, intent TEXT, confidence TEXT,
            applied INTEGER DEFAULT 0, decided_at TEXT,
            PRIMARY KEY (user_id, message_id)
        )""", ("message_id", "thread_id", "received_at", "sender", "subject",
               "job_id", "intent", "confidence", "applied", "decided_at"),
        add_owner=True)
    # Same name as the historical index, for the same reason as
    # idx_outreach_account_identity.
    conn.execute("""CREATE INDEX IF NOT EXISTS idx_email_events_job
                    ON email_events(user_id, job_id)""")


# The personal cursors of `state` from before multi-user: the mail reading
# window and the pause. `source_health` is not one: it describes collection,
# shared by everyone.
#
# `SYNC_KEY` is written out in full: importing `src.mail.pipeline` would make a
# loop (pipeline -> database -> migrations). A test checks they are equal.
PERSONAL_STATE_KEYS = ("gmail_last_sync", PAUSE_KEY)


def _m6_personal_state(conn: sqlite3.Connection) -> None:
    # A plain UPDATE, not OR REPLACE: if `user:1:<key>` already exists (a case
    # the `schema_migrations` register makes unreachable in production, this
    # migration only applying once), OR REPLACE would silently overwrite the
    # existing row, with the older value of the two. A bare UPDATE hits the
    # PRIMARY KEY constraint and makes the migration fail loudly rather than
    # overwrite a cursor.
    for key in PERSONAL_STATE_KEYS:
        conn.execute("UPDATE state SET key = ? WHERE key = ?",
                     (user_state_key(OWNER_USER_ID, key), key))


def _m7_feedback(conn: sqlite3.Connection) -> None:
    # `reasons`, `rating` and `comment` already exist: `_add_missing_columns`
    # set them before any migration, even on a very old database.
    _rebuild(conn, "feedback", """
        CREATE TABLE {name} (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            job_id TEXT NOT NULL, vote TEXT NOT NULL, created_at TEXT NOT NULL,
            rating INTEGER, comment TEXT, reasons TEXT,
            PRIMARY KEY (user_id, job_id)
        )""", ("job_id", "vote", "created_at", "rating", "comment", "reasons"),
        add_owner=True)


def _m8_applications(conn: sqlite3.Connection) -> None:
    # No foreign key on job_id, as today: `Database.forget` deletes an offer to
    # have it judged again, and an ON DELETE CASCADE would take the
    # applications with it.
    _rebuild(conn, "applications", """
        CREATE TABLE {name} (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            job_id TEXT NOT NULL, generated_at TEXT NOT NULL, letter_path TEXT,
            status TEXT NOT NULL DEFAULT 'prepared', status_at TEXT,
            PRIMARY KEY (user_id, job_id)
        )""", ("job_id", "generated_at", "letter_path", "status", "status_at"),
        add_owner=True)


def _m20_user_preferences(conn: sqlite3.Connection) -> None:
    """Each user's declared expectations (batch 3).

    A single JSON document per user rather than a column per field: the form
    will evolve, and each added field would otherwise cost a migration.
    Validation lives in `user_prefs.validate`, not in the schema. `ON DELETE
    CASCADE`: deleting an account takes its expectations with it.
    """
    conn.execute("""
        CREATE TABLE user_preferences (
            user_id    INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            data       TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)


def _m30_user_job_scores(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS user_job_scores (
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        excluded TEXT, prescore INTEGER, score INTEGER, axes TEXT,
        refined_at TEXT, notified_at TEXT, PRIMARY KEY (user_id, job_id))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_user_job_scores_rank "
                 "ON user_job_scores(user_id, score DESC)")


def _m31_job_facts(conn: sqlite3.Connection) -> None:
    present = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    for column, ddl in (("sectors", "TEXT"), ("technologies", "TEXT"),
                        ("esn", "INTEGER")):
        if column not in present:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {column} {ddl}")


def _m40_budget(conn: sqlite3.Connection) -> None:
    """The enforced budget (batch 3 of open expectations).

    `budget_exempt`: account no. 1 is born exempt, because it pays the bill and
    the exemption keeps what it has today (nothing stops it). `budget_credits`:
    the admin's one-off top-ups, valid for the single calendar month (UTC) they
    name. `ON DELETE CASCADE`: a top-up makes no sense without its account,
    unlike the costs in `llm_usage`.
    """
    present = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if "budget_exempt" not in present:
        conn.execute("ALTER TABLE users ADD COLUMN budget_exempt INTEGER"
                     " NOT NULL DEFAULT 0")
    conn.execute("UPDATE users SET budget_exempt = 1 WHERE id = 1")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS budget_credits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            month TEXT NOT NULL,
            eur REAL NOT NULL,
            at TEXT NOT NULL,
            created_by INTEGER REFERENCES users(id) ON DELETE SET NULL
        )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_budget_credits_user_month "
                 "ON budget_credits(user_id, month)")


def _m41_search_plan_runs(conn: sqlite3.Connection) -> None:
    """The search plan (batch 5 of open expectations): one row per query
    already run. `last_run_at` orders the rotation; the cumulative counters say
    what it brings — fetched, new, through the pre-LLM gate — and feed the
    preview's cost estimate."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS search_plan_runs (
            key TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            term TEXT NOT NULL,
            place TEXT NOT NULL,
            last_run_at TEXT NOT NULL,
            runs INTEGER NOT NULL DEFAULT 0,
            fetched INTEGER NOT NULL DEFAULT 0,
            new INTEGER NOT NULL DEFAULT 0,
            passed INTEGER NOT NULL DEFAULT 0,
            last_fetched INTEGER NOT NULL DEFAULT 0,
            users INTEGER NOT NULL DEFAULT 0
        )""")


def _m42_user_language(conn: sqlite3.Connection) -> None:
    """The interface language chosen by each account (web and Telegram).
    NULL means "not chosen yet": the web negotiates with the browser, and
    Telegram uses the default language."""
    present = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if "language" not in present:
        conn.execute("ALTER TABLE users ADD COLUMN language TEXT")


def _m43_job_text_in_english(conn: sqlite3.Connection) -> None:
    """The English version of an offer's summary and risks.

    `summary` and `risks` stay what they were, in French; annotation now
    writes both languages. NULL for the offers annotated before: they show
    their French text to everyone until they are annotated again.
    """
    present = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    for column in ("summary_en", "risks_en"):
        if column not in present:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {column} TEXT")


def _m44_owner_name_accent(conn: sqlite3.Connection) -> None:
    """Account no. 1's placeholder name gets its accent back.

    Migration 1 wrote "Proprietaire"; only that exact placeholder is
    touched, never a name the owner chose.
    """
    conn.execute("UPDATE users SET display_name = ? WHERE id = ?"
                 " AND display_name = 'Proprietaire'",
                 (OWNER_PLACEHOLDER_NAME, OWNER_USER_ID))


def _m45_job_fingerprint(conn: sqlite3.Connection) -> None:
    """The content fingerprint of each offer, stored (audit bug 11).

    `dedup.deduplicate` only compares the offers of one cycle: the same
    opening read on WTTJ, then on LinkedIn six hours later, was annotated and
    shown twice. With the fingerprint in the table, the cycle finds the twin
    already there. Existing rows are filled from their title, company and
    place, as the cycle computes it.
    """
    from types import SimpleNamespace

    from src.dedup import content_fingerprint

    present = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    if "fingerprint" not in present:
        conn.execute("ALTER TABLE jobs ADD COLUMN fingerprint TEXT")
    rows = conn.execute(
        "SELECT id, title, company, location, country FROM jobs "
        "WHERE fingerprint IS NULL").fetchall()
    conn.executemany(
        "UPDATE jobs SET fingerprint = ? WHERE id = ?",
        [(content_fingerprint(SimpleNamespace(
            title=title or "", company=company or "",
            location=location or "", country=country)), job_id)
         for job_id, title, company, location, country in rows])
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_fingerprint "
                 "ON jobs(fingerprint)")


def _m46_job_id_indexes(conn: sqlite3.Connection) -> None:
    """With foreign keys on, deleting a job scans every table that references
    it. `user_job_scores` (primary key (user_id, job_id)) and `outreach_actions`
    had no index starting with job_id: forgetting thousands of rows took
    seconds under the write lock, longer than the busy timeout."""
    conn.execute("CREATE INDEX IF NOT EXISTS idx_user_job_scores_job "
                 "ON user_job_scores(job_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_outreach_actions_job "
                 "ON outreach_actions(job_id)")


def _m47_application_events(conn: sqlite3.Connection) -> None:
    """The history of each application, and its follow-up date (quarter,
    project 1).

    `applications` only kept the last status: when an application was sent,
    or how long it sat at "acknowledged", was lost at the next move — and the
    funnel needs exactly that. Each move now leaves a row; the rows already
    there get one, at their last known date, marked `backfill`.

    No foreign key on `job_id`, as for `applications`: `Database.forget`
    deletes an offer to have it judged again, its history must survive.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS application_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            job_id TEXT NOT NULL,
            status TEXT NOT NULL,
            at TEXT NOT NULL,
            source TEXT NOT NULL
        )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_application_events_user_at "
                 "ON application_events(user_id, at)")
    present = {row[1] for row in conn.execute("PRAGMA table_info(applications)")}
    if "follow_up_at" not in present:
        conn.execute("ALTER TABLE applications ADD COLUMN follow_up_at TEXT")
    conn.execute("""
        INSERT INTO application_events (user_id, job_id, status, at, source)
        SELECT user_id, job_id, status, COALESCE(status_at, generated_at),
               'backfill'
        FROM applications""")


def _m48_manual_offers(conn: sqlite3.Connection) -> None:
    """Offers added by hand, and the channel of an application (quarter,
    projects 2 and 5).

    `jobs.added_by`: the account that pasted the URL. NULL for everything the
    collection found, which stays shared; set, the offer is that account's
    alone. No foreign key: SQLite cannot add one with ALTER TABLE, and an
    account's deletion removes its offers explicitly.

    `applications.channel`: how one applied (direct, referral...), the
    vocabulary of `opportunities.CHANNELS`. NULL = not said.
    """
    present = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    if "added_by" not in present:
        conn.execute("ALTER TABLE jobs ADD COLUMN added_by INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_added_by "
                 "ON jobs(added_by) WHERE added_by IS NOT NULL")
    present = {row[1] for row in conn.execute("PRAGMA table_info(applications)")}
    if "channel" not in present:
        conn.execute("ALTER TABLE applications ADD COLUMN channel TEXT")


def _m49_thresholds_and_fidelity(conn: sqlite3.Connection) -> None:
    """Relative thresholds, and the measured fidelity of each score (quarter,
    project 4).

    The expectations' new default is "relative". Account no. 1's thresholds
    were set on purpose, in points: its stored document is pinned to
    "absolute" rather than switched behind its back. Other accounts move to
    the rank, which is what makes their Telegram speak.

    `user_fidelity`: one row per account and per night, the Spearman between
    its score and its ratings, so the trend can be shown.
    """
    import json

    row = conn.execute("SELECT data FROM user_preferences WHERE user_id = ?",
                       (OWNER_USER_ID,)).fetchone()
    if row is not None:
        data = json.loads(row[0])
        if "threshold_mode" not in data:
            data["threshold_mode"] = "absolute"
            conn.execute("UPDATE user_preferences SET data = ? WHERE user_id = ?",
                         (json.dumps(data, ensure_ascii=False), OWNER_USER_ID))
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_fidelity (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            day TEXT NOT NULL,
            n INTEGER NOT NULL,
            rho REAL,
            PRIMARY KEY (user_id, day)
        )""")


def _m50_user_gmail(conn: sqlite3.Connection) -> None:
    """Each account's Gmail connection (quarter, project 3).

    The token is encrypted (`src/mail/accounts.py`); `client` says which OAuth
    client issued it ("web" from the board, "desktop" for account no. 1's
    historical token), since a token refreshes only with its own client.
    `last_error` = "revoked" stops the reading until the account reconnects.
    """
    # The OAuth "state" is a one-time link like the others: the table's
    # CHECK learns its purpose.
    _rebuild(conn, "one_time_tokens", """
        CREATE TABLE {name} (
            token_hash TEXT PRIMARY KEY,
            purpose TEXT NOT NULL
                CHECK (purpose IN ('invite', 'reset', 'telegram', 'gmail')),
            email TEXT,
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT
        )""", ("token_hash", "purpose", "email", "user_id", "created_by",
               "expires_at", "used_at"), add_owner=False)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_gmail (
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            address TEXT NOT NULL,
            refresh_token_enc TEXT NOT NULL,
            client TEXT NOT NULL DEFAULT 'web',
            connected_at TEXT NOT NULL,
            last_ok_at TEXT,
            last_error TEXT
        )""")


def _m51_interviews(conn: sqlite3.Connection) -> None:
    """The date of an application's next interview (UX phase 3).

    The board followed an application up to "Interview" without saying when
    it was: nothing to put in a calendar. `applications.interview_at` is a UTC
    instant (the page sends the reader's local time with its offset), NULL
    when none is planned; `interview_place` says where (an address, a video
    link), free text.

    `follow_ups_done` counts the reminders sent since the application left
    (0, 1, 2): the board asks for a first one at J+7, a second at J+14, then
    stops asking.
    """
    present = {row[1] for row in conn.execute("PRAGMA table_info(applications)")}
    if "interview_at" not in present:
        conn.execute("ALTER TABLE applications ADD COLUMN interview_at TEXT")
    if "interview_place" not in present:
        conn.execute("ALTER TABLE applications ADD COLUMN interview_place TEXT")
    if "follow_ups_done" not in present:
        conn.execute("ALTER TABLE applications ADD COLUMN follow_ups_done "
                     "INTEGER NOT NULL DEFAULT 0")


def _m52_email_verification(conn: sqlite3.Connection) -> None:
    """Email confirmation and reset by email (2026-11-30).

    `users.email_verified_at`: when the account proved it receives mail at
    its address, NULL until then. One-time links learn the "verify" purpose.
    """
    present = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if "email_verified_at" not in present:
        conn.execute("ALTER TABLE users ADD COLUMN email_verified_at TEXT")
    _rebuild(conn, "one_time_tokens", """
        CREATE TABLE {name} (
            token_hash TEXT PRIMARY KEY,
            purpose TEXT NOT NULL
                CHECK (purpose IN ('invite', 'reset', 'telegram', 'gmail',
                                   'verify')),
            email TEXT,
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT
        )""", ("token_hash", "purpose", "email", "user_id", "created_by",
               "expires_at", "used_at"), add_owner=False)


def _m53_shortlist_closed_duplicates(conn: sqlite3.Connection) -> None:
    """The rating no longer says "I will apply"; the reader closes and
    merges offers by hand (2026-12-04).

    `shortlist`: the offers this user intends to apply to. Until now a rating
    of 3 or more sent an offer to the Workbench, so a 4 given to an offer one
    likes without wanting it filled the pipeline. The backfill takes every
    verdict the Workbench showed (`up` and `meh`), so that it opens on the
    same list the day after the deployment.

    `jobs.closed_at` / `closed_by`: an offer the reader saw closed. An
    aggregator's silence proves nothing (`LISTING_MAX_DAYS`), the reader's
    "this ad is gone" does.

    `duplicate_reports`: two offers the reader said are one. The hidden one
    gets `filter_reason = 'duplicate:<kept>'`; the report keeps who said it
    and lets the detection learn (`dedup.learned_aliases`). No foreign key on
    `job_id`, as in `feedback` and `applications`: `Database.forget` deletes
    an offer to have it judged again.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS shortlist (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            job_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (user_id, job_id)
        )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_shortlist_job_id "
                 "ON shortlist(job_id)")
    conn.execute("""
        INSERT OR IGNORE INTO shortlist (user_id, job_id, created_at)
        SELECT user_id, job_id, created_at FROM feedback
        WHERE vote IN ('up', 'meh')""")

    present = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    if "closed_at" not in present:
        conn.execute("ALTER TABLE jobs ADD COLUMN closed_at TEXT")
    if "closed_by" not in present:
        conn.execute("ALTER TABLE jobs ADD COLUMN closed_by INTEGER")
    # The employer spelled one way (`dedup.company_key`), indexed: the
    # near-twin search of `Database.find_twin` reads one employer at a time.
    if "company_key" not in present:
        conn.execute("ALTER TABLE jobs ADD COLUMN company_key TEXT")
    from src.dedup import company_key
    rows = conn.execute(
        "SELECT id, company FROM jobs WHERE company_key IS NULL").fetchall()
    conn.executemany("UPDATE jobs SET company_key = ? WHERE id = ?",
                     [(company_key(company), job_id) for job_id, company in rows])
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_company_key "
                 "ON jobs(company_key)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS duplicate_reports (
            job_id TEXT PRIMARY KEY,
            twin_id TEXT NOT NULL,
            user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            created_at TEXT NOT NULL
        )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_duplicate_reports_twin "
                 "ON duplicate_reports(twin_id)")


def _m54_user_imap(conn: sqlite3.Connection) -> None:
    """Any mailbox through IMAP and an application password (2026-12-04).

    The password is encrypted with the Gmail tokens' key
    (`src/mail/imap.py`); `last_error` = "revoked" (login refused) stops the
    reading until the account saves a new one.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_imap (
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            host TEXT NOT NULL,
            port INTEGER NOT NULL DEFAULT 993,
            username TEXT NOT NULL,
            password_enc TEXT NOT NULL,
            connected_at TEXT NOT NULL,
            last_ok_at TEXT,
            last_error TEXT
        )""")


def _m55_imap_auth(conn: sqlite3.Connection) -> None:
    """How an IMAP box signs in: an application password, or Microsoft's
    consent (2026-12-04). The secret stays in `password_enc`, encrypted."""
    present = {row[1] for row in conn.execute("PRAGMA table_info(user_imap)")}
    if "auth" not in present:
        conn.execute("ALTER TABLE user_imap ADD COLUMN auth TEXT NOT NULL "
                     "DEFAULT 'password'")


def _m56_application_rounds(conn: sqlite3.Connection) -> None:
    """The rounds of an application's interview process, as JSON
    (`src/rounds.py`, 2026-12-04)."""
    present = {row[1] for row in conn.execute("PRAGMA table_info(applications)")}
    if "rounds" not in present:
        conn.execute("ALTER TABLE applications ADD COLUMN rounds TEXT")


MIGRATIONS: list[Migration] = [
    (1, "accounts, sessions and single-use links", _m1_accounts),
    (2, "opportunities per user", _m2_opportunities),
    (3, "prospecting accounts per user", _m3_outreach_accounts),
    (4, "contacts: one LinkedIn profile per account", _m4_outreach_contacts),
    (5, "emails per user", _m5_email_events),
    (6, "mail reading window and pause per user", _m6_personal_state),
    (7, "verdicts per user", _m7_feedback),
    (8, "applications per user", _m8_applications),
    (10, "llm_usage", _m10_llm_usage),
    (11, "admin_audit", _m11_admin_audit),
    (20, "user_preferences", _m20_user_preferences),
    (30, "user_job_scores", _m30_user_job_scores),
    (31, "jobs : sectors, technologies, esn", _m31_job_facts),
    (40, "enforced budget: exemption and top-ups", _m40_budget),
    (41, "search plan: query runs", _m41_search_plan_runs),
    (42, "users: interface language", _m42_user_language),
    (43, "jobs: summary and risks in English", _m43_job_text_in_english),
    (44, "users: accent on the owner's placeholder name", _m44_owner_name_accent),
    (45, "jobs: stored content fingerprint", _m45_job_fingerprint),
    (46, "indexes on job_id of the tables that reference jobs",
     _m46_job_id_indexes),
    (47, "applications: history and follow-up date", _m47_application_events),
    (48, "jobs: added by hand; applications: channel", _m48_manual_offers),
    (49, "relative thresholds; fidelity per night", _m49_thresholds_and_fidelity),
    (50, "Gmail per account", _m50_user_gmail),
    (51, "applications: interview date, reminders done", _m51_interviews),
    (52, "users: email confirmation; links: verify", _m52_email_verification),
    (53, "shortlist, closed offers, duplicate reports",
     _m53_shortlist_closed_duplicates),
    (54, "IMAP mailbox per account", _m54_user_imap),
    (55, "IMAP: sign-in by password or Microsoft", _m55_imap_auth),
    (56, "applications: interview rounds", _m56_application_rounds),
]


def apply_migrations(conn: sqlite3.Connection) -> list[int]:
    """Applies the pending migrations, returns their numbers.

    Foreign keys are off during the operation: recreating a parent table with
    `foreign_keys = ON` would trigger the child tables' `ON DELETE` at the DROP
    (prospecting actions would lose their contact). The pragma only has an
    effect outside a transaction, hence its place here. Instead, each migration
    is checked with `foreign_key_check` before and after (see
    `_new_violations`): it fails if it creates a violation that did not exist
    before it. Earlier violations, if there are any in production, do not block
    startup.

    `legacy_alter_table` is also forced ON for the duration: without it, a
    `DROP TABLE` then `RENAME` fails as soon as a view or a trigger references
    the old table, and even `foreign_keys = OFF` does not prevent a `RENAME TO`
    from rewriting the other tables' `REFERENCES`. It is SQLite's documented
    twelve-step procedure to recreate a table carrying foreign keys.
    """
    numbers = [number for number, _, _ in MIGRATIONS]
    if numbers != sorted(set(numbers)):
        raise RuntimeError("MIGRATIONS must be sorted by number, without duplicates")
    if conn.in_transaction:
        # `isolation_level = None` below silently commits any transaction
        # opened by the caller: better to refuse outright than to commit in its
        # place without being asked.
        raise RuntimeError(
            "apply_migrations wants a connection with no open transaction")

    previous_isolation = conn.isolation_level
    previous_foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    previous_legacy_alter = conn.execute(
        "PRAGMA legacy_alter_table").fetchone()[0]
    conn.isolation_level = None          # BEGIN and COMMIT by hand
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("PRAGMA legacy_alter_table = ON")
    applied: list[int] = []
    try:
        done = applied_numbers(conn)
        for number, name, step in MIGRATIONS:
            if number in done:
                continue
            conn.execute("BEGIN IMMEDIATE")
            try:
                before_rows = _violations(conn)
                before_pages = _table_rootpages(conn)
                step(conn)
                after_rows = _violations(conn)
                after_pages = _table_rootpages(conn)
                broken = _new_violations(
                    before_rows, before_pages, after_rows, after_pages)
                if broken:
                    # rowid may be missing (recreated table, see
                    # _new_violations): sorting is done on the text
                    # representation rather than comparing None with an
                    # integer.
                    detail = sorted(broken, key=str)[:5]
                    raise sqlite3.IntegrityError(
                        f"migration {number} ({name}): foreign keys "
                        f"broken {detail}")
                conn.execute(
                    "INSERT INTO schema_migrations (number, name, applied_at)"
                    " VALUES (?, ?, ?)", (number, name, _now()))
                conn.execute("COMMIT")
            except BaseException:
                # A migration that cut its transaction (a COMMIT, an
                # executescript) would make the ROLLBACK fail, and that error
                # would hide the real cause — the worst possible diagnosis in a
                # production restart loop.
                try:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                except sqlite3.Error:
                    logger.exception(
                        "cannot roll back migration %d", number)
                logger.error("migration %d (%s) failed", number, name)
                raise
            logger.info("migration %d applied: %s", number, name)
            applied.append(number)
    finally:
        # Pragmas only really take effect outside a transaction: a transaction
        # still open here (a BEGIN IMMEDIATE that failed before even starting,
        # for instance) would make them silent no-ops, and foreign keys would
        # stay off on this connection without anyone noticing.
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.execute(
            f"PRAGMA foreign_keys = {'ON' if previous_foreign_keys else 'OFF'}")
        conn.execute(
            "PRAGMA legacy_alter_table = "
            f"{'ON' if previous_legacy_alter else 'OFF'}")
        conn.isolation_level = previous_isolation
    return applied
