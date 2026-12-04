"""Preferences storage: the table, reading, writing, account #1."""
import json
from pathlib import Path

import pytest

from src.config import load_config
from src.database import Database
from src.main import load_profile
from src.user_prefs import (SCHEMA_VERSION, PreferencesError, UserPreferences, ensure_owner_preferences,
                            from_config, load, save, saved_at, validate)
from src.users import OWNER_USER_ID, UserRepository
from tests.conftest import EXAMPLE_CONFIG

PROFILE = load_profile("config/profile.example.yaml")


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "prefs.db"))


@pytest.fixture
def alice(db):
    return UserRepository(db).create("alice@example.fr", "Alice",
                                     "un mot de passe assez long")


@pytest.fixture
def cfg(monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    return load_config(EXAMPLE_CONFIG)


def _owner(db):
    """User #1, whether a batch 1 migration already created it or not."""
    repo = UserRepository(db)
    owner = repo.get(OWNER_USER_ID) or repo.create(
        "owner@example.fr", "Owner", "un mot de passe assez long")
    assert owner.id == OWNER_USER_ID
    return owner


def test_the_migration_creates_the_preferences_table(tmp_path):
    db = Database(str(tmp_path / "m.db"))

    with db._conn() as conn:
        columns = {row["name"]
                    for row in conn.execute("PRAGMA table_info(user_preferences)")}
        # The amendment's registry (point 1), not `user_version`: a database
        # that already has batch 6's 51 must still receive 20.
        applied_ones = {row["number"]
                      for row in conn.execute("SELECT number FROM schema_migrations")}

    assert columns == {"user_id", "data", "updated_at"}
    assert 20 in applied_ones


def test_the_migration_sits_in_the_lot3_range_and_keeps_the_order():
    """Six plans written in parallel share `MIGRATIONS`: an entry outside its
    range, or misplaced, would skip another batch's migration on an already
    up-to-date database."""
    from src.migrations import MIGRATIONS

    numbers = [number for number, _, _ in MIGRATIONS]
    assert 20 in numbers
    assert numbers == sorted(numbers)
    name = next(name for number, name, _ in MIGRATIONS if number == 20)
    assert name == "user_preferences"


def test_a_user_without_preferences_reads_the_defaults(db, alice):
    """The case of the invitee arriving on /board/preferences: the page opens
    on defaults, not on an error."""
    assert load(db, alice.id) == UserPreferences()
    assert saved_at(db, alice.id) is None


def test_what_is_saved_is_read_back(db, alice):
    p = validate({"zones": [{"place": "fr:region:bretagne", "bonus": 10},
                            {"place": "fr:city:nantes", "radius_km": 40}],
                  "zones_only": True, "remote": "refused",
                  "onsite_days_penalty": {"4": 6},
                  "wanted_families": ["data_eng"]})

    save(db, alice.id, p)

    assert load(db, alice.id) == p
    assert saved_at(db, alice.id) is not None


def test_saving_again_replaces(db, alice):
    save(db, alice.id, validate({"digest_size": 3}))
    save(db, alice.id, validate({"digest_size": 8}))

    assert load(db, alice.id).digest_size == 8


def test_an_invalid_object_is_never_written(db, alice):
    """`save` revalidates: a caller that modified the object by hand (batch 4,
    a script) cannot write what the page would refuse."""
    p = UserPreferences()
    p.alert_threshold = 99

    with pytest.raises(PreferencesError):
        save(db, alice.id, p)
    assert saved_at(db, alice.id) is None


def test_a_field_dropped_by_a_later_version_does_not_block_the_read(db, alice):
    save(db, alice.id, UserPreferences())
    with db._conn() as conn:
        raw = json.loads(conn.execute(
            "SELECT data FROM user_preferences WHERE user_id = ?",
            (alice.id,)).fetchone()["data"])
        raw["ancien_champ"] = 1
        conn.execute("UPDATE user_preferences SET data = ? WHERE user_id = ?",
                     (json.dumps(raw), alice.id))

    assert load(db, alice.id) == UserPreferences()


def test_preferences_belong_to_their_user(db, alice):
    bob = UserRepository(db).create("bob@example.fr", "Bob",
                                    "un autre mot de passe long")
    save(db, alice.id, validate({"digest_size": 9}))

    assert load(db, bob.id).digest_size == 5


def test_deleting_a_user_deletes_its_preferences(db, alice):
    save(db, alice.id, UserPreferences())

    UserRepository(db).delete(alice.id)

    assert saved_at(db, alice.id) is None


def test_the_owner_is_prefilled_from_the_config(db, cfg):
    _owner(db)

    assert ensure_owner_preferences(db, cfg, PROFILE) is True
    assert load(db, OWNER_USER_ID) == from_config(cfg, PROFILE)


def test_a_second_start_keeps_what_the_owner_changed(db, cfg):
    _owner(db)
    ensure_owner_preferences(db, cfg, PROFILE)
    p = load(db, OWNER_USER_ID)
    p.digest_size = 9
    save(db, OWNER_USER_ID, p)

    assert ensure_owner_preferences(db, cfg, PROFILE) is False
    assert load(db, OWNER_USER_ID).digest_size == 9


def test_no_owner_no_prefill(db, cfg):
    repo = UserRepository(db)
    if repo.get(OWNER_USER_ID) is not None:
        # The repository refuses to delete account #1 (batch 1 safeguard): we
        # go through a direct query for this single test of the missing path.
        with db._conn() as conn:
            conn.execute("DELETE FROM user_preferences WHERE user_id = ?",
                         (OWNER_USER_ID,))
            conn.execute("DELETE FROM users WHERE id = ?", (OWNER_USER_ID,))

    assert ensure_owner_preferences(db, cfg, PROFILE) is False


def test_a_config_the_form_refuses_does_not_stop_the_bot(db, cfg, caplog):
    """An unreachable threshold in config.yml must not prevent the bot from
    starting: it is guarded by `test_config.py`, and as long as the
    `multi_user_scoring` flag is false, account #1 is scored by the config."""
    _owner(db)
    cfg.search.alert_threshold = 90

    assert ensure_owner_preferences(db, cfg, PROFILE) is False
    assert saved_at(db, OWNER_USER_ID) is None
    assert "alert_threshold" in caplog.text


def test_the_bot_prefills_the_owner_at_start():
    """`main()` cannot be tested without Telegram: we read the source, like
    `test_no_public_bind.py`."""
    source = Path("src/main.py").read_text(encoding="utf-8")
    assert "ensure_owner_preferences(db, config, profile)" in source


# --- schema v2 (2026-10-09) --------------------------------------------------

def _store_raw(db, user_id, data):
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO user_preferences (user_id, data, updated_at) "
            "VALUES (?, ?, '2026-09-21T00:00:00+00:00') "
            "ON CONFLICT(user_id) DO UPDATE SET data = excluded.data",
            (user_id, json.dumps(data)))


def test_a_stored_v3_document_splits_its_levels(db, alice):
    _store_raw(db, alice.id, {"schema_version": 3,
                              "excluded_levels": ["internship", "lead"]})

    p = load(db, alice.id)

    assert p.schema_version == SCHEMA_VERSION
    assert p.excluded_levels == ["internship", "apprenticeship", "lead", "staff"]


def test_a_stored_v1_document_is_read_as_v2(db, alice):
    _store_raw(db, alice.id, {"wanted_families": ["data_eng"],
                              "digest_size": 8})

    p = load(db, alice.id)

    assert p.schema_version == SCHEMA_VERSION
    assert p.digest_size == 8
    assert "data_engineer" in p.jobs
    assert p.countries == ["FR"]


def test_a_stored_v2_document_gets_zones(db, alice):
    """Schema 3: region, cities and excluded zones become zones, without
    changing a point (see `test_user_prefs.test_the_scorer_scores_the_same_
    through_scoring_prefs`)."""
    _store_raw(db, alice.id, {
        "schema_version": 2,
        "region_bonus": {"grand_ouest": 18, "province": 5, "idf": 0,
                         "remote": 2},
        "city_bonus": {"angers": 4, "lyon": 3},
        "excluded_zones": ["idf"]})

    p = load(db, alice.id)

    assert p.schema_version == SCHEMA_VERSION
    zones = {z["place"]: (z["bonus"], z["excluded"]) for z in p.zones}
    assert zones["fr:country:fr"] == (5, False)
    assert zones["fr:region:bretagne"] == (18, False)
    assert zones["fr:dept:79"] == (18, False)
    assert zones["fr:region:ile-de-france"] == (0, True)
    assert zones["fr:city:angers"] == (22, False)      # 4 + grand ouest
    assert zones["fr:city:lyon"] == (8, False)         # 3 + province
    assert (p.zones_only, p.remote, p.remote_bonus) == (False, "preferred", 2)


def test_a_v2_document_that_excluded_remote_refuses_it(db, alice):
    _store_raw(db, alice.id, {"schema_version": 2,
                              "excluded_zones": ["remote"]})

    p = load(db, alice.id)

    assert (p.zones, p.remote) == ([], "refused")


def test_the_owner_v1_document_is_upgraded_with_his_config_terms(db, cfg):
    """In production, account #1's document already exists, in v1: the generic
    migration does not know its terms, startup adds them, and keeps what it had
    set."""
    _owner(db)
    v1 = json.loads(json.dumps(
        {k: v for k, v in from_config(cfg, PROFILE).__dict__.items()
         if k not in {"jobs", "custom_jobs", "title_exclude", "levels",
                      "countries", "companies_liked", "companies_blocked",
                      "schema_version", "zones", "zones_only", "remote",
                      "remote_bonus"}}, default=str))
    v1["region_bonus"] = dict(cfg.search.preferences.region_bonus)
    v1["city_bonus"] = dict(cfg.search.preferences.city_bonus)
    v1["onsite_days_penalty"] = {str(k): v for k, v in
                                 from_config(cfg, PROFILE).onsite_days_penalty.items()}
    v1["digest_size"] = 9
    v1["wanted_families"] = ["data_eng", "autre"]
    _store_raw(db, OWNER_USER_ID, v1)

    assert ensure_owner_preferences(db, cfg, PROFILE) is True
    p = load(db, OWNER_USER_ID)
    assert p.digest_size == 9
    assert p.jobs == from_config(cfg, PROFILE).jobs
    assert p.custom_jobs == from_config(cfg, PROFILE).custom_jobs
    assert p.title_exclude == from_config(cfg, PROFILE).title_exclude
    assert p.zones == from_config(cfg, PROFILE).zones
    # Only once.
    assert ensure_owner_preferences(db, cfg, PROFILE) is False
