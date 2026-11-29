# tests/test_admin_audit.py
"""The admin action log."""
import pytest

from src import admin_audit
from src.database import Database
from src.users import UserRepository
from tests.user_fixtures import make_user


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "audit.db"))


def test_an_entry_is_read_back_with_the_actor_name(db):
    admin = make_user(db, "admin@exemple.fr", "Admine", admin=True)
    member = make_user(db, "membre@exemple.fr", "Membre")

    admin_audit.log(db, actor_id=admin.id, action="impersonate",
                    target_id=member.id, target_email=member.email)

    [entry] = admin_audit.recent(db)
    assert entry["action"] == "impersonate"
    assert entry["actor_name"] == "Admine"
    assert entry["target_id"] == member.id
    assert entry["target_email"] == "membre@exemple.fr"
    assert entry["at"].endswith("+00:00")


def test_the_newest_entry_comes_first(db):
    admin = make_user(db, "admin@exemple.fr", "Admine", admin=True)
    admin_audit.log(db, actor_id=admin.id, action="invite",
                    target_email="un@exemple.fr")
    admin_audit.log(db, actor_id=admin.id, action="invite",
                    target_email="deux@exemple.fr")

    assert [e["target_email"] for e in admin_audit.recent(db)] == [
        "deux@exemple.fr", "un@exemple.fr"]


def test_the_limit_is_respected(db):
    admin = make_user(db, "admin@exemple.fr", "Admine", admin=True)
    for i in range(5):
        admin_audit.log(db, actor_id=admin.id, action="budget",
                        detail=f"essai {i}")

    assert len(admin_audit.recent(db, limit=3)) == 3


def test_an_unknown_action_is_refused(db):
    with pytest.raises(ValueError, match="impersonnate"):
        admin_audit.log(db, actor_id=None, action="impersonnate")


def test_an_entry_survives_the_deletion_of_its_actor(db):
    """The log must not lose a row because the admin left."""
    old_admin = make_user(db, "ancien@exemple.fr", "Ancien", admin=True)
    admin_audit.log(db, actor_id=old_admin.id, action="invite",
                    target_email="x@exemple.fr")

    UserRepository(db).delete(old_admin.id)

    [entry] = admin_audit.recent(db)
    assert entry["actor_id"] is None
    assert entry["actor_name"] is None
    assert entry["target_email"] == "x@exemple.fr"
