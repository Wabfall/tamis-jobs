# tests/test_admin_migrations.py
"""Batch 2's two tables: the LLM counter and the admin log."""
from src.database import Database
from src.migrations import MIGRATIONS
from src.users import UserRepository
from tests.user_fixtures import make_user


def _columns(db, table):
    with db._conn() as conn:
        return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def test_llm_usage_has_the_columns_of_the_spec(tmp_path):
    db = Database(str(tmp_path / "m.db"))

    assert _columns(db, "llm_usage") == {
        "user_id", "at", "purpose", "input_tokens", "output_tokens", "cost_eur",
    }


def test_admin_audit_has_its_columns(tmp_path):
    db = Database(str(tmp_path / "m.db"))

    assert _columns(db, "admin_audit") == {
        "id", "at", "actor_id", "action", "target_id", "target_email", "detail",
    }


def test_both_migrations_are_in_the_registry(tmp_path):
    """Contract amendment, point 1: a registry and not `user_version`."""
    db = Database(str(tmp_path / "m.db"))

    with db._conn() as conn:
        applied = {r[0] for r in conn.execute("SELECT number FROM schema_migrations")}
    assert {10, 11} <= applied


def test_the_batch_2_migrations_sit_in_their_range_and_in_order():
    """The contract reserves 10-19 for batch 2; `apply_migrations` follows the
    list order. An entry added at the end of the list after batch 3's (20+)
    would be applied out of order."""
    numbers = [number for number, _, _ in MIGRATIONS]
    assert {10, 11} <= set(numbers)
    assert numbers == sorted(numbers)


def test_deleting_a_user_keeps_its_cost_lines(tmp_path):
    """The cost was paid: deleting the account must not erase it from the
    month. `ON DELETE SET NULL`, as in the spec."""
    db = Database(str(tmp_path / "m.db"))
    user = make_user(db, "parti@exemple.fr", "Parti")
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO llm_usage (user_id, at, purpose, input_tokens,"
            " output_tokens, cost_eur) VALUES (?, ?, 'refine', 10, 5, 0.01)",
            (user.id, "2026-09-21T10:00:00+00:00"))

    UserRepository(db).delete(user.id)

    with db._conn() as conn:
        rows = conn.execute("SELECT user_id, cost_eur FROM llm_usage").fetchall()
    assert [tuple(r) for r in rows] == [(None, 0.01)]


def test_deleting_a_user_keeps_the_audit_trail(tmp_path):
    db = Database(str(tmp_path / "m.db"))
    admin = make_user(db, "admin@exemple.fr", "Admine", admin=True)
    member = make_user(db, "membre@exemple.fr", "Membre")
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO admin_audit (at, actor_id, action, target_id,"
            " target_email) VALUES (?, ?, 'impersonate', ?, ?)",
            ("2026-09-21T10:00:00+00:00", admin.id, member.id, member.email))

    UserRepository(db).delete(member.id)

    with db._conn() as conn:
        row = conn.execute(
            "SELECT actor_id, target_id, target_email FROM admin_audit").fetchone()
    assert tuple(row) == (admin.id, None, "membre@exemple.fr")
