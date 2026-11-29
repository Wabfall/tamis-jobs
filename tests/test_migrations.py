"""Numbered migrations: in order, one transaction each, and nothing half done."""
import sqlite3

import pytest

from src import migrations
from src.database import Database
from src.users import (OWNER_USER_ID, PLACEHOLDER_EMAIL, UNUSABLE_PASSWORD,
                       user_state_key)


def _connect(tmp_path, name="m.db"):
    return sqlite3.connect(str(tmp_path / name))


def _probe(table):
    def step(conn):
        conn.execute(f"CREATE TABLE {table} (x INTEGER)")
    return step


def _tables(conn):
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_pending_migrations_run_in_order_and_are_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(migrations, "MIGRATIONS",
                        [(1, "un", _probe("un")), (4, "quatre", _probe("quatre"))])
    conn = _connect(tmp_path)

    assert migrations.apply_migrations(conn) == [1, 4]
    assert migrations.applied_numbers(conn) == {1, 4}
    assert [r[0] for r in conn.execute(
        "SELECT name FROM schema_migrations ORDER BY number")] == ["un", "quatre"]
    assert migrations.apply_migrations(conn) == []


def test_only_the_missing_ones_run(tmp_path, monkeypatch):
    monkeypatch.setattr(migrations, "MIGRATIONS", [(4, "quatre", _probe("quatre"))])
    conn = _connect(tmp_path)
    migrations.apply_migrations(conn)

    # A batch shipped later, with a smaller number: without a registry, it
    # would be skipped forever.
    monkeypatch.setattr(migrations, "MIGRATIONS",
                        [(1, "un", _probe("un")), (4, "quatre", _probe("quatre"))])

    assert migrations.apply_migrations(conn) == [1]
    assert "un" in _tables(conn)


def test_a_failing_migration_leaves_no_trace_and_keeps_the_previous_ones(
        tmp_path, monkeypatch):
    def broken(conn):
        conn.execute("CREATE TABLE moitie (x INTEGER)")
        raise RuntimeError("panne au milieu")

    monkeypatch.setattr(migrations, "MIGRATIONS",
                        [(1, "un", _probe("un")), (2, "casse", broken)])
    conn = _connect(tmp_path)

    with pytest.raises(RuntimeError):
        migrations.apply_migrations(conn)

    assert "un" in _tables(conn)
    assert "moitie" not in _tables(conn)
    assert migrations.applied_numbers(conn) == {1}


def test_foreign_keys_are_back_on_afterwards(tmp_path, monkeypatch):
    monkeypatch.setattr(migrations, "MIGRATIONS", [(1, "un", _probe("un"))])
    conn = _connect(tmp_path)
    conn.execute("PRAGMA foreign_keys = ON")

    migrations.apply_migrations(conn)

    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_a_migration_that_breaks_a_foreign_key_is_refused(tmp_path, monkeypatch):
    def orphan(conn):
        conn.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE enfant (pid INTEGER REFERENCES parent(id))")
        conn.execute("INSERT INTO enfant VALUES (42)")

    monkeypatch.setattr(migrations, "MIGRATIONS", [(1, "orphelin", orphan)])
    conn = _connect(tmp_path)

    with pytest.raises(sqlite3.IntegrityError):
        migrations.apply_migrations(conn)

    assert "enfant" not in _tables(conn)
    assert migrations.applied_numbers(conn) == set()


def test_an_unsorted_list_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(migrations, "MIGRATIONS",
                        [(2, "deux", _probe("deux")), (1, "un", _probe("un"))])

    with pytest.raises(RuntimeError):
        migrations.apply_migrations(_connect(tmp_path))


def test_the_database_applies_the_migrations_on_open(tmp_path, monkeypatch):
    monkeypatch.setattr(migrations, "MIGRATIONS", [(1, "sonde", _probe("sonde"))])

    db = Database(str(tmp_path / "jobs.db"))

    with db._conn() as conn:
        assert "sonde" in _tables(conn)
        # db._conn() sets a sqlite3.Row row_factory (see Database._conn): a Row
        # never equals a bare tuple, hence the conversion.
        rows = conn.execute("SELECT number FROM schema_migrations").fetchall()
        assert [tuple(r) for r in rows] == [(1,)]


def test_recreating_a_table_does_not_refuse_a_preexisting_orphan(
        tmp_path, monkeypatch):
    """DROP+RENAME recompacts rowids (1,3,5 -> 1,2,3). Comparing foreign key
    violations tuple by tuple (table, rowid, parent, fkid) would make an orphan
    already present look like a new one, and would wrongly refuse a migration
    that broke nothing."""
    conn = _connect(tmp_path)
    conn.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO parent VALUES (1)")
    conn.execute(
        "CREATE TABLE enfant (id INTEGER PRIMARY KEY,"
        " pid INTEGER REFERENCES parent(id))")
    conn.execute("INSERT INTO enfant VALUES (1, 1)")   # saine
    conn.execute("INSERT INTO enfant VALUES (3, 99)")  # orpheline preexistante
    conn.execute("INSERT INTO enfant VALUES (5, 1)")   # saine
    conn.commit()

    def recreate(conn):
        conn.execute(
            "CREATE TABLE enfant_new (id INTEGER PRIMARY KEY,"
            " pid INTEGER REFERENCES parent(id))")
        conn.execute(
            "INSERT INTO enfant_new (pid) SELECT pid FROM enfant ORDER BY id")
        conn.execute("DROP TABLE enfant")
        conn.execute("ALTER TABLE enfant_new RENAME TO enfant")

    monkeypatch.setattr(migrations, "MIGRATIONS", [(1, "recreation", recreate)])

    assert migrations.apply_migrations(conn) == [1]
    row = conn.execute("SELECT pid FROM enfant WHERE pid = 99").fetchone()
    assert row == (99,)


def test_a_swap_between_two_untouched_rows_is_still_refused(tmp_path, monkeypatch):
    """Without table recreation, the rowid stays a reliable row identity. A
    migration that repairs a pre-existing orphan (id=2) while breaking, through
    a separate UPDATE, another row that was healthy (id=1) must stay refused:
    counting violations only by (table, parent, fkid), without caring about the
    rowid when it is still trustworthy, would make this swap look like a status
    quo (one violation less, another more, same count)."""
    conn = _connect(tmp_path)
    conn.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO parent VALUES (1)")
    conn.execute(
        "CREATE TABLE enfant (id INTEGER PRIMARY KEY,"
        " pid INTEGER REFERENCES parent(id))")
    conn.execute("INSERT INTO enfant VALUES (1, 1)")   # saine
    conn.execute("INSERT INTO enfant VALUES (2, 99)")  # orpheline preexistante
    conn.commit()

    def swap_in_place(conn):
        conn.execute("UPDATE enfant SET pid = 1 WHERE id = 2")   # repairs the orphan
        conn.execute("UPDATE enfant SET pid = 77 WHERE id = 1")  # breaks a healthy row

    monkeypatch.setattr(migrations, "MIGRATIONS", [(1, "swap", swap_in_place)])

    with pytest.raises(sqlite3.IntegrityError):
        migrations.apply_migrations(conn)

    # nothing is kept: the original healthy row must stay intact, the whole
    # migration having been rolled back.
    assert conn.execute("SELECT pid FROM enfant WHERE id = 1").fetchone() == (1,)
    assert migrations.applied_numbers(conn) == set()


def test_a_fresh_database_has_the_account_tables_and_the_owner(tmp_path):
    db = Database(str(tmp_path / "jobs.db"))

    with db._conn() as conn:
        tables = _tables(conn)
        owner = conn.execute(
            "SELECT * FROM users WHERE id = ?", (OWNER_USER_ID,)).fetchone()

    assert {"users", "sessions", "one_time_tokens"} <= tables
    assert owner["is_admin"] == 1 and owner["is_active"] == 1
    assert owner["email"] == PLACEHOLDER_EMAIL
    assert owner["password_hash"] == UNUSABLE_PASSWORD


def test_the_owner_is_not_duplicated_on_reopen(tmp_path):
    path = str(tmp_path / "jobs.db")
    Database(path)
    db = Database(path)

    with db._conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1


def test_one_time_tokens_only_accept_the_three_purposes(tmp_path):
    db = Database(str(tmp_path / "jobs.db"))

    with pytest.raises(sqlite3.IntegrityError):
        with db._conn() as conn:
            conn.execute(
                "INSERT INTO one_time_tokens (token_hash, purpose, expires_at) "
                "VALUES ('h', 'autre', '2030-01-01T00:00:00+00:00')")


def test_personal_state_keys_are_prefixed():
    assert user_state_key(3, "gmail_last_sync") == "user:3:gmail_last_sync"


def test_an_email_with_capitals_is_refused_by_the_schema(tmp_path):
    """The "always lowercase" comment must be enforced by the database: UNIQUE
    alone is case-sensitive, and would let a duplicate through."""
    db = Database(str(tmp_path / "jobs.db"))

    with pytest.raises(sqlite3.IntegrityError):
        with db._conn() as conn:
            conn.execute(
                "INSERT INTO users (email, display_name, password_hash,"
                " created_at) VALUES ('Jean@x.fr', 'Jean', '!', '2030-01-01')")


def test_the_migrated_state_keys_are_the_ones_the_code_uses():
    from src.mail.pipeline import SYNC_KEY
    from src.pause import PAUSE_KEY
    assert set(migrations.PERSONAL_STATE_KEYS) == {SYNC_KEY, PAUSE_KEY}


def test_m6_personal_state_is_idempotent(tmp_path):
    """A future rework moving from the current UPDATE to an INSERT must not
    produce `user:1:user:1:gmail_last_sync` if the function is replayed on a
    database where it already ran."""
    conn = _connect(tmp_path, "idem.db")
    conn.execute(
        "CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    for key in migrations.PERSONAL_STATE_KEYS:
        conn.execute("INSERT INTO state (key, value) VALUES (?, 'x')", (key,))

    migrations._m6_personal_state(conn)
    migrations._m6_personal_state(conn)

    keys = {r[0] for r in conn.execute("SELECT key FROM state")}
    assert keys == {user_state_key(1, key) for key in migrations.PERSONAL_STATE_KEYS}


@pytest.mark.parametrize("before, after", [
    ("Proprietaire", "Propriétaire"),   # migration 1's placeholder
    ("Camille", "Camille"),             # a name the owner chose stays
])
def test_migration_44_only_accents_the_placeholder_name(tmp_path, before, after):
    db = Database(str(tmp_path / "m.db"))
    with db._conn() as conn:
        conn.execute("UPDATE users SET display_name = ? WHERE id = ?",
                     (before, OWNER_USER_ID))
        migrations._m44_owner_name_accent(conn)
        name = conn.execute("SELECT display_name FROM users WHERE id = ?",
                            (OWNER_USER_ID,)).fetchone()[0]
    assert name == after
