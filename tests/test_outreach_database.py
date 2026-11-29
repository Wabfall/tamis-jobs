import sqlite3
from datetime import datetime, timezone

import pytest

from src import migrations
from src.database import Database
from src.users import UserRepository
from tests.user_fixtures import make_user


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "outreach.db"))


def account_payload(**overrides):
    payload = {
        "name": "Akeneo",
        "city": "Nantes",
        "lane": "cdi",
        "segment": "data_tech",
        "tier": "A-",
        "priority": "P0",
        "reason": "Equipe Data identifiee",
        "source_url": "https://careers.akeneo.com/",
        "verified_at": "2026-09-20T00:00:00+00:00",
    }
    payload.update(overrides)
    return payload


def test_fresh_database_contains_the_three_outreach_tables(db):
    with sqlite3.connect(db._path) as conn:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}

    assert {"outreach_accounts", "outreach_contacts",
            "outreach_actions"} <= tables


def test_an_account_can_be_created_and_filtered(db):
    akeneo = db.create_outreach_account(**account_payload(), user_id=1)
    db.create_outreach_account(**account_payload(
        name="Groupe SYD", lane="freelance", segment="intermediary",
        tier=None, priority="P1"), user_id=1)

    accounts = db.list_outreach_accounts(lane="cdi", priority="P0", user_id=1)

    assert [account["id"] for account in accounts] == [akeneo["id"]]
    assert accounts[0]["status"] == "a_rechercher"


def test_same_account_and_city_cannot_be_created_twice(db):
    db.create_outreach_account(**account_payload(), user_id=1)

    with pytest.raises(sqlite3.IntegrityError):
        db.create_outreach_account(**account_payload(name="  AKENEO  "), user_id=1)


def test_a_contact_and_an_action_appear_in_the_account_detail(db):
    account = db.create_outreach_account(**account_payload(), user_id=1)
    contact = db.create_outreach_contact(
        account_id=account["id"], full_name="Camille Larpin",
        role="Head of Data", contact_kind="manager",
        linkedin_url="https://fr.linkedin.com/in/camille-larpin",
        source_url="https://careers.akeneo.com/",
        verified_at="2026-09-20T00:00:00+00:00",
     user_id=1)
    due_at = "2026-09-24T09:00:00+00:00"
    action = db.create_outreach_action(
        account_id=account["id"], contact_id=contact["id"],
        action_type="linkedin_message", state="planned", due_at=due_at,
        draft="Bonjour Camille",
     user_id=1)

    detail = db.get_outreach_account(account["id"], user_id=1)

    assert detail["contacts"][0]["full_name"] == "Camille Larpin"
    assert detail["actions"][0]["id"] == action["id"]
    assert detail["next_action_at"] == due_at


def test_finishing_the_only_planned_action_clears_the_next_action(db):
    account = db.create_outreach_account(**account_payload(), user_id=1)
    action = db.create_outreach_action(
        account_id=account["id"], action_type="verify", state="planned",
        due_at="2026-09-21T09:00:00+00:00",
     user_id=1)

    db.update_outreach_action(
        action["id"], state="done",
        occurred_at=datetime(2026, 9, 21, 8, tzinfo=timezone.utc).isoformat(),
        result="reply",
     user_id=1)

    assert db.get_outreach_account(account["id"], user_id=1)["next_action_at"] is None


def test_deleting_an_account_cascades_to_professional_contacts(db):
    account = db.create_outreach_account(**account_payload(), user_id=1)
    db.create_outreach_contact(
        account_id=account["id"], full_name="Camille Larpin",
        contact_kind="manager",
     user_id=1)

    db.delete_outreach_account(account["id"], user_id=1)

    with sqlite3.connect(db._path) as conn:
        assert conn.execute("SELECT count(*) FROM outreach_contacts").fetchone()[0] == 0


# --- Isolation (Task 10, migrations 3 and 4) ---------------------------------

def _action(account_id, user_id, **extra):
    return dict(user_id=user_id, account_id=account_id, action_type="email",
                state="planned", due_at="2030-01-01T09:00:00+00:00", **extra)


def test_each_user_sees_only_his_accounts(db):
    b = make_user(db)
    mine = db.create_outreach_account(**account_payload(), user_id=1)

    assert db.list_outreach_accounts(user_id=b.id) == []
    assert db.get_outreach_account(mine["id"], user_id=b.id) is None
    assert [a["id"] for a in db.list_outreach_accounts(user_id=1)] == [mine["id"]]


def test_two_users_may_track_the_same_company(db):
    b = make_user(db)
    db.create_outreach_account(**account_payload(), user_id=1)

    theirs = db.create_outreach_account(**account_payload(), user_id=b.id)

    assert theirs["user_id"] == b.id


def test_b_cannot_change_or_delete_an_account_of_a(db):
    b = make_user(db)
    mine = db.create_outreach_account(**account_payload(), user_id=1)

    assert db.update_outreach_account(mine["id"], user_id=b.id, priority="P2") is None
    assert db.delete_outreach_account(mine["id"], user_id=b.id) is False
    assert db.get_outreach_account(mine["id"], user_id=1)["priority"] == "P0"


def test_b_cannot_hang_a_contact_or_an_action_on_an_account_of_a(db):
    b = make_user(db)
    mine = db.create_outreach_account(**account_payload(), user_id=1)

    with pytest.raises(LookupError):
        db.create_outreach_contact(user_id=b.id, account_id=mine["id"],
                                   full_name="Intrus", contact_kind="peer")
    with pytest.raises(LookupError):
        db.create_outreach_action(**_action(mine["id"], b.id))


def test_b_cannot_read_or_change_an_action_of_a(db):
    b = make_user(db)
    mine = db.create_outreach_account(**account_payload(), user_id=1)
    action = db.create_outreach_action(**_action(mine["id"], 1))

    assert db.get_outreach_action(action["id"], user_id=b.id) is None
    assert db.update_outreach_action(action["id"], user_id=b.id, note="x") is None
    assert db.get_outreach_action(action["id"], user_id=1)["note"] is None


def test_the_same_linkedin_profile_may_be_tracked_by_two_users(db):
    b = make_user(db)
    url = "https://www.linkedin.com/in/camille"
    for user_id in (1, b.id):
        account = db.create_outreach_account(**account_payload(), user_id=user_id)
        db.create_outreach_contact(user_id=user_id, account_id=account["id"],
                                   full_name="Camille", contact_kind="peer",
                                   linkedin_url=url)


def test_deleting_a_user_cascades_to_his_prospection(db):
    """Cascade asked for by batch 1's review: deleting a user takes away its
    prospecting accounts, hence their contacts and their actions -- without
    touching account #1's."""
    b = make_user(db)
    mine = db.create_outreach_account(**account_payload(), user_id=1)
    theirs = db.create_outreach_account(**account_payload(
        name="Groupe SYD", lane="freelance", segment="intermediary",
        tier=None, priority="P1"), user_id=b.id)
    contact = db.create_outreach_contact(
        user_id=b.id, account_id=theirs["id"], full_name="Doll",
        contact_kind="peer")
    db.create_outreach_action(
        user_id=b.id, account_id=theirs["id"], contact_id=contact["id"],
        action_type="email", state="planned",
        due_at="2030-01-01T09:00:00+00:00")

    UserRepository(db).delete(b.id)

    with db._conn() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM outreach_accounts WHERE id = ?",
            (theirs["id"],)).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM outreach_contacts WHERE account_id = ?",
            (theirs["id"],)).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM outreach_actions WHERE account_id = ?",
            (theirs["id"],)).fetchone()[0] == 0
    assert db.get_outreach_account(mine["id"], user_id=1) is not None


def test_the_migration_keeps_contacts_and_actions_attached(tmp_path, monkeypatch):
    """Recreating the accounts with foreign keys enabled would have emptied the
    actions' `contact_id` (ON DELETE SET NULL) at DROP time."""
    from src import migrations
    path = str(tmp_path / "ancienne.db")
    with monkeypatch.context() as patch:
        patch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:1])
        old = Database(path)                 # historical schema + accounts
        with old._conn() as conn:
            conn.execute(
                "INSERT INTO outreach_accounts (id, name, city, lane, segment, "
                "priority, status, created_at, updated_at) VALUES "
                "(5, 'Akeneo', 'Nantes', 'cdi', 'data_tech', 'P0', "
                "'a_rechercher', 'c', 'u')")
            conn.execute(
                "INSERT INTO outreach_contacts (id, account_id, full_name, "
                "contact_kind, linkedin_url, created_at, updated_at) VALUES "
                "(9, 5, 'Camille', 'peer', 'https://l/in/c', 'c', 'u')")
            conn.execute(
                "INSERT INTO outreach_actions (account_id, contact_id, "
                "action_type, state, due_at, created_at, updated_at) VALUES "
                "(5, 9, 'email', 'planned', '2030-01-01', 'c', 'u')")

    db = Database(path)

    account = db.get_outreach_account(5, user_id=1)
    assert account["user_id"] == 1
    assert [c["id"] for c in account["contacts"]] == [9]
    assert account["actions"][0]["contact_id"] == 9


# --- Three proofs required on top of what the plan asks ----------------------

def test_the_migration_loses_no_row_and_no_column_for_outreach(tmp_path, monkeypatch):
    """Required proof: every row, with all its columns intact (not only the
    id), attached to account #1. Two accounts, two contacts, two actions, with
    varied NULL fields so as not to settle for a single happy case."""
    path = str(tmp_path / "deux_comptes.db")
    with monkeypatch.context() as patch:
        patch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:1])
        old = Database(path)
        with old._conn() as conn:
            conn.execute(
                "INSERT INTO outreach_accounts (id, name, city, lane, segment, "
                "tier, priority, status, reason, source_url, verified_at, "
                "next_action_at, created_at, updated_at) VALUES "
                "(5, 'Akeneo', 'Nantes', 'cdi', 'data_tech', 'A-', 'P0', "
                "'a_rechercher', 'Equipe Data', 'https://a', '2026-09-20', "
                "NULL, 'c5', 'u5')")
            conn.execute(
                "INSERT INTO outreach_accounts (id, name, city, lane, segment, "
                "tier, priority, status, reason, source_url, verified_at, "
                "next_action_at, created_at, updated_at) VALUES "
                "(6, 'Groupe SYD', NULL, 'freelance', 'intermediary', NULL, "
                "'P1', 'contacte', NULL, NULL, NULL, '2026-09-25', 'c6', 'u6')")
            conn.execute(
                "INSERT INTO outreach_contacts (id, account_id, full_name, "
                "role, contact_kind, linkedin_url, public_email, source_url, "
                "intro_via, verified_at, notes, created_at, updated_at) VALUES "
                "(9, 5, 'Camille', 'Head of Data', 'manager', 'https://l/c', "
                "'c@x.fr', 'https://a', 'ami', '2026-09-20', 'note', 'cc9', "
                "'uc9')")
            conn.execute(
                "INSERT INTO outreach_contacts (id, account_id, full_name, "
                "role, contact_kind, linkedin_url, public_email, source_url, "
                "intro_via, verified_at, notes, created_at, updated_at) VALUES "
                "(10, 6, 'Doll', NULL, 'peer', NULL, NULL, NULL, NULL, NULL, "
                "NULL, 'cc10', 'uc10')")
            conn.execute(
                "INSERT INTO outreach_actions (id, account_id, contact_id, "
                "job_id, prospect_urn, action_type, state, due_at, occurred_at, "
                "draft, note, result, created_at, updated_at) VALUES "
                "(20, 5, 9, NULL, NULL, 'email', 'planned', '2030-01-01', NULL, "
                "'brouillon', NULL, NULL, 'ca20', 'ua20')")
            conn.execute(
                "INSERT INTO outreach_actions (id, account_id, contact_id, "
                "job_id, prospect_urn, action_type, state, due_at, occurred_at, "
                "draft, note, result, created_at, updated_at) VALUES "
                "(21, 6, 10, NULL, 'urn:x', 'linkedin_message', 'done', NULL, "
                "'2026-09-01', NULL, 'fait', 'reply', 'ca21', 'ua21')")

    db = Database(path)

    with db._conn() as conn:
        accounts = {r["id"]: dict(r) for r in
                   conn.execute("SELECT * FROM outreach_accounts")}
        contacts = {r["id"]: dict(r) for r in
                   conn.execute("SELECT * FROM outreach_contacts")}
        actions = {r["id"]: dict(r) for r in
                  conn.execute("SELECT * FROM outreach_actions")}

    assert len(accounts) == 2 and len(contacts) == 2 and len(actions) == 2
    assert accounts[5] == dict(
        id=5, user_id=1, name="Akeneo", city="Nantes", lane="cdi",
        segment="data_tech", tier="A-", priority="P0", status="a_rechercher",
        reason="Equipe Data", source_url="https://a", verified_at="2026-09-20",
        next_action_at=None, created_at="c5", updated_at="u5")
    assert accounts[6] == dict(
        id=6, user_id=1, name="Groupe SYD", city=None, lane="freelance",
        segment="intermediary", tier=None, priority="P1", status="contacte",
        reason=None, source_url=None, verified_at=None,
        next_action_at="2026-09-25", created_at="c6", updated_at="u6")
    assert contacts[9] == dict(
        id=9, account_id=5, full_name="Camille", role="Head of Data",
        contact_kind="manager", linkedin_url="https://l/c",
        public_email="c@x.fr", source_url="https://a", intro_via="ami",
        verified_at="2026-09-20", notes="note", created_at="cc9",
        updated_at="uc9")
    assert contacts[10] == dict(
        id=10, account_id=6, full_name="Doll", role=None, contact_kind="peer",
        linkedin_url=None, public_email=None, source_url=None, intro_via=None,
        verified_at=None, notes=None, created_at="cc10", updated_at="uc10")
    assert actions[20]["contact_id"] == 9 and actions[20]["draft"] == "brouillon"
    assert actions[21]["contact_id"] == 10 and actions[21]["result"] == "reply"


def test_the_migration_rebuilds_indexes_unique_constraints_and_foreign_keys(
        tmp_path):
    """Required proof: a forgotten index, uniqueness constraint or foreign key
    does not show in tests and costs dearly in production.
    `idx_outreach_contacts_linkedin` must cover (account_id, linkedin_url),
    never linkedin_url alone -- the trap named by the plan."""
    db = Database(str(tmp_path / "index.db"))

    with db._conn() as conn:
        account_indexes = {r["name"]: r["unique"] for r in
                           conn.execute("PRAGMA index_list(outreach_accounts)")}
        account_fk = [dict(r) for r in
                     conn.execute("PRAGMA foreign_key_list(outreach_accounts)")]
        contact_indexes = {r["name"]: r["unique"] for r in
                           conn.execute("PRAGMA index_list(outreach_contacts)")}
        contact_fk = [dict(r) for r in
                     conn.execute("PRAGMA foreign_key_list(outreach_contacts)")]
        linkedin_index_columns = [
            r["name"] for r in
            conn.execute("PRAGMA index_info(idx_outreach_contacts_linkedin)")]

    assert account_indexes.get("idx_outreach_account_identity") == 1
    assert any(fk["table"] == "users" and fk["from"] == "user_id"
              for fk in account_fk)
    assert contact_indexes.get("idx_outreach_contacts_linkedin") == 1
    assert "idx_outreach_contacts_account" in contact_indexes
    assert any(fk["table"] == "outreach_accounts" and fk["from"] == "account_id"
              for fk in contact_fk)
    assert linkedin_index_columns == ["account_id", "linkedin_url"]


def test_migration_3_is_atomic_if_it_fails_partway(tmp_path, monkeypatch):
    """Required proof: a failure in the middle of migration 3 must leave
    nothing half done."""
    path = str(tmp_path / "panne3.db")
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE outreach_accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, city TEXT,
        lane TEXT NOT NULL, segment TEXT NOT NULL, tier TEXT,
        priority TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'a_rechercher',
        reason TEXT, source_url TEXT, verified_at TEXT, next_action_at TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    conn.execute(
        "INSERT INTO outreach_accounts (id, name, city, lane, segment, tier, "
        "priority, status, reason, source_url, verified_at, next_action_at, "
        "created_at, updated_at) VALUES (5, 'Akeneo', 'Nantes', 'cdi', "
        "'data_tech', 'A-', 'P0', 'a_rechercher', NULL, NULL, NULL, NULL, "
        "'c', 'u')")
    conn.commit()

    all_migrations = list(migrations.MIGRATIONS)
    monkeypatch.setattr(migrations, "MIGRATIONS",
                        [m for m in all_migrations if m[0] == 1])
    migrations.apply_migrations(conn)   # sets account #1 alone

    real_rebuild = migrations._rebuild

    def flaky_rebuild(c, table, *args, **kwargs):
        if table == "outreach_accounts":
            raise RuntimeError("panne au milieu de la migration 3")
        return real_rebuild(c, table, *args, **kwargs)

    monkeypatch.setattr(migrations, "_rebuild", flaky_rebuild)
    monkeypatch.setattr(migrations, "MIGRATIONS", all_migrations)

    with pytest.raises(RuntimeError):
        migrations.apply_migrations(conn)

    cols = [r[1] for r in conn.execute("PRAGMA table_info(outreach_accounts)")]
    row = conn.execute("SELECT * FROM outreach_accounts").fetchone()
    assert "user_id" not in cols
    assert row == (5, "Akeneo", "Nantes", "cdi", "data_tech", "A-", "P0",
                  "a_rechercher", None, None, None, None, "c", "u")
    # Migration 2 (unrelated, tables still empty) had time to pass before 3
    # failed: each migration is its own transaction.
    assert migrations.applied_numbers(conn) == {1, 2}


def test_migration_4_is_atomic_if_it_fails_partway(tmp_path, monkeypatch):
    """Required proof, same thing on migration 4: a failure leaves nothing half
    done there, and does not revert migration 3 either, already committed
    before it."""
    path = str(tmp_path / "panne4.db")
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE outreach_accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, city TEXT,
        lane TEXT NOT NULL, segment TEXT NOT NULL, tier TEXT,
        priority TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'a_rechercher',
        reason TEXT, source_url TEXT, verified_at TEXT, next_action_at TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE outreach_contacts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES outreach_accounts(id),
        full_name TEXT NOT NULL, role TEXT, contact_kind TEXT NOT NULL,
        linkedin_url TEXT UNIQUE, public_email TEXT, source_url TEXT,
        intro_via TEXT, verified_at TEXT, notes TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    conn.execute(
        "INSERT INTO outreach_accounts (id, name, city, lane, segment, tier, "
        "priority, status, reason, source_url, verified_at, next_action_at, "
        "created_at, updated_at) VALUES (5, 'Akeneo', 'Nantes', 'cdi', "
        "'data_tech', 'A-', 'P0', 'a_rechercher', NULL, NULL, NULL, NULL, "
        "'c', 'u')")
    conn.execute(
        "INSERT INTO outreach_contacts (id, account_id, full_name, role, "
        "contact_kind, linkedin_url, public_email, source_url, intro_via, "
        "verified_at, notes, created_at, updated_at) VALUES (9, 5, "
        "'Camille', NULL, 'manager', 'https://l/c', NULL, NULL, NULL, NULL, "
        "NULL, 'cc', 'uc')")
    conn.commit()

    all_migrations = list(migrations.MIGRATIONS)
    monkeypatch.setattr(migrations, "MIGRATIONS",
                        [m for m in all_migrations if m[0] == 1])
    migrations.apply_migrations(conn)

    real_rebuild = migrations._rebuild

    def flaky_rebuild(c, table, *args, **kwargs):
        if table == "outreach_contacts":
            raise RuntimeError("panne au milieu de la migration 4")
        return real_rebuild(c, table, *args, **kwargs)

    monkeypatch.setattr(migrations, "_rebuild", flaky_rebuild)
    monkeypatch.setattr(migrations, "MIGRATIONS", all_migrations)

    with pytest.raises(RuntimeError):
        migrations.apply_migrations(conn)

    cols = [r[1] for r in conn.execute("PRAGMA table_info(outreach_contacts)")]
    row = conn.execute("SELECT * FROM outreach_contacts").fetchone()
    assert "user_id" not in cols        # contacts never get one
    assert row == (9, 5, "Camille", None, "manager", "https://l/c", None,
                  None, None, None, None, "cc", "uc")
    # Migration 3, for its part, had already committed before 4 failed: a
    # failed transaction does not undo another one already done.
    assert migrations.applied_numbers(conn) == {1, 2, 3}
    account_cols = [r[1] for r in
                   conn.execute("PRAGMA table_info(outreach_accounts)")]
    assert "user_id" in account_cols

