"""Telegram par utilisateur : drapeau, envois personnels, exploitation."""
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from telegram.error import Forbidden

from src.database import Database
from src.pause import is_paused, set_paused
from src.notifier import NoChatLinked
from src.telegram_notify import (CycleChannel, multi_user_enabled,
                                 owner_channel, personal_scores, personalise,
                                 run_digest, send_personal_alerts,
                                 send_personal_digests)
from src.users import OWNER_USER_ID, UserRepository
from tests.conftest import make_job
from tests.scoring_fixtures import mark_saved
from tests.telegram_fixtures import FakeScores, RecordingNotifier, member, owner, prefs


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "t.db"))


@pytest.fixture
def users(db):
    return UserRepository(db)


def test_the_flag_defaults_to_the_historical_path():
    assert multi_user_enabled(None) is False
    assert multi_user_enabled(SimpleNamespace()) is False
    assert multi_user_enabled(SimpleNamespace(multi_user_scoring=True)) is True


def test_the_pause_used_here_is_the_one_of_batch_1(db):
    """Amendment guard: a single pause module. If this test breaks, a second
    one was reintroduced, and the bot would write a key the send loops do not
    read."""
    import src.telegram_notify as tn

    set_paused(db, OWNER_USER_ID, True)

    assert tn.is_paused is is_paused
    assert tn.is_paused(db, OWNER_USER_ID) is True


def test_personalise_puts_the_user_s_score_on_a_copy():
    job = make_job(score=60)
    job.score_growth = 50

    personal = personalise(job, {"score": 88, "prescore": 80, "refined": True,
                              "axes": {"growth": 90, "stack": 70}})

    assert (personal.score, personal.score_growth, personal.score_stack) == (88, 90, 70)
    assert (job.score, job.score_growth) == (60, 50), "l'original ne bouge pas"
    assert personal.id == job.id


def test_personalise_without_axes_changes_only_the_score():
    job = make_job(score=60)
    job.score_stack = 55

    personal = personalise(job, {"score": 75, "prescore": 75, "axes": {},
                              "refined": False})

    assert (personal.score, personal.score_stack) == (75, 55)


def _score_row(db, user_id, job_id, score, excluded=None):
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO user_job_scores (user_id, job_id, excluded, prescore, score)"
            " VALUES (?, ?, ?, ?, ?)",
            (user_id, job_id, excluded, score, score))


def test_personal_scores_reads_the_user_s_own_rows(db, users):
    alice = member(users, "alice@example.com")
    bob = member(users, "bob@example.com")
    job = make_job()
    db.save(job, filter_reason=None)
    _score_row(db, alice.id, job.id, 81)

    assert personal_scores(db, alice.id, [job.id]) == {job.id: 81}
    assert personal_scores(db, bob.id, [job.id]) == {}
    assert personal_scores(db, alice.id, []) == {}


def test_an_excluded_offer_has_no_personal_score(db, users):
    alice = member(users, "alice@example.com")
    job = make_job()
    db.save(job, filter_reason=None)
    _score_row(db, alice.id, job.id, None, excluded="famille:analyst")

    assert personal_scores(db, alice.id, [job.id]) == {}


def _alerts(notifier):
    return sorted((chat, job.id, job.score)
                  for chat, kind, job in notifier.sent if kind == "alert")


async def test_each_user_gets_their_own_alerts_in_their_own_chat(db, users):
    boss = owner(users, chat_id="42")
    bob = member(users, "bob@example.com", chat_id="77")
    a, b = make_job(url="https://x/a"), make_job(url="https://x/b")
    scores = FakeScores(pending={boss.id: [(a, {"score": 85})],
                                 bob.id: [(b, {"score": 90})]})
    notifier = RecordingNotifier()

    sent_ids = await send_personal_alerts(db, notifier, users, scores,
                                          prefs_for=lambda uid: prefs(alert=80))

    assert sent_ids == {boss.id: 1, bob.id: 1}
    assert _alerts(notifier) == sorted([("42", a.id, 85), ("77", b.id, 90)])


async def test_the_threshold_is_each_user_s_own(db, users):
    boss = owner(users, chat_id="42")
    bob = member(users, "bob@example.com", chat_id="77")
    scores = FakeScores()

    await send_personal_alerts(
        db, RecordingNotifier(), users, scores,
        prefs_for=lambda uid: prefs(alert=70 if uid == bob.id else 85))

    assert sorted(scores.thresholds) == sorted([(boss.id, 85), (bob.id, 70)])


async def test_an_alert_is_sent_once(db, users):
    boss = owner(users, chat_id="42")
    scores = FakeScores(pending={boss.id: [(make_job(), {"score": 90})]})
    notifier = RecordingNotifier()

    for _ in range(2):
        await send_personal_alerts(db, notifier, users, scores,
                                   prefs_for=lambda uid: prefs())

    assert len(notifier.chats("alert")) == 1


async def test_a_user_who_blocked_the_bot_does_not_stop_the_others(db, users,
                                                                   caplog):
    boss = owner(users, chat_id="42")
    bob = member(users, "bob@example.com", chat_id="77")
    a, b = make_job(url="https://x/a"), make_job(url="https://x/b")
    scores = FakeScores(pending={boss.id: [(a, {"score": 90})],
                                 bob.id: [(b, {"score": 90})]})
    notifier = RecordingNotifier(
        fail={"42": Forbidden("Forbidden: bot was blocked by the user")})

    with caplog.at_level(logging.WARNING):
        await send_personal_alerts(db, notifier, users, scores,
                                   prefs_for=lambda uid: prefs())

    assert notifier.chats("alert") == ["77"]
    assert scores.notified.get(boss.id, set()) == set(), "rien de marque pour lui"
    assert users.get(boss.id).telegram_chat_id == "42", "jamais delie d'office"
    assert "blocked the bot" in caplog.text


async def test_any_other_telegram_failure_is_isolated_too(db, users):
    owner(users, chat_id="42")
    bob = member(users, "bob@example.com", chat_id="77")
    scores = FakeScores(pending={OWNER_USER_ID: [(make_job(url="https://x/a"),
                                                  {"score": 90})],
                                 bob.id: [(make_job(url="https://x/b"),
                                           {"score": 90})]})
    notifier = RecordingNotifier(fail={"42": RuntimeError("réseau")})

    await send_personal_alerts(db, notifier, users, scores,
                               prefs_for=lambda uid: prefs())

    assert notifier.chats("alert") == ["77"]


async def test_a_paused_user_gets_no_alert(db, users):
    boss = owner(users, chat_id="42")
    set_paused(db, boss.id, True)
    scores = FakeScores(pending={boss.id: [(make_job(), {"score": 90})]})
    notifier = RecordingNotifier()

    await send_personal_alerts(db, notifier, users, scores,
                               prefs_for=lambda uid: prefs())

    assert notifier.sent == []
    assert scores.notified == {}


async def test_an_unlinked_user_is_skipped(db, users):
    alice = member(users, "alice@example.com")
    scores = FakeScores(pending={alice.id: [(make_job(), {"score": 90})]})

    await send_personal_alerts(db, RecordingNotifier(), users, scores,
                               prefs_for=lambda uid: prefs())

    assert scores.thresholds == []


async def test_an_old_offer_waits_for_the_digest_instead(db, users):
    """When the flag flips, the whole stock is unnotified: without a bound,
    everyone would receive hundreds of alerts at once."""
    boss = owner(users, chat_id="42")
    aged = make_job()
    aged.first_seen = datetime.now(timezone.utc) - timedelta(days=3)
    scores = FakeScores(pending={boss.id: [(aged, {"score": 95})]})
    notifier = RecordingNotifier()

    await send_personal_alerts(db, notifier, users, scores,
                               prefs_for=lambda uid: prefs())

    assert notifier.sent == []
    assert scores.notified.get(boss.id, set()) == set()


async def test_each_user_gets_a_digest_cut_to_their_own_size(db, users):
    boss = owner(users, chat_id="42")
    bob = member(users, "bob@example.com", chat_id="77")
    stock = [make_job(url=f"https://x/{i}") for i in range(4)]
    scores = FakeScores(pending={boss.id: [(j, {"score": 60}) for j in stock],
                                 bob.id: [(j, {"score": 60}) for j in stock]})
    notifier = RecordingNotifier()

    mark_saved(db, *users.list_active())
    shown = await send_personal_digests(
        db, notifier, users, scores,
        prefs_for=lambda uid: prefs(digest=55, size=3 if uid == bob.id else 2))

    assert shown == {boss.id: 2, bob.id: 3}
    assert len(scores.notified[bob.id]) == 3
    assert sorted(notifier.chats("digest")) == ["42", "77"]


async def test_the_digest_reads_the_stock_at_the_user_s_digest_threshold(db, users):
    boss = owner(users, chat_id="42")
    scores = FakeScores()

    mark_saved(db, *users.list_active())
    await send_personal_digests(db, RecordingNotifier(), users, scores,
                                prefs_for=lambda uid: prefs(digest=61))

    assert scores.thresholds == [(boss.id, 61)]


async def test_an_empty_morning_still_says_so_to_each_user(db, users):
    owner(users, chat_id="42")
    notifier = RecordingNotifier()

    mark_saved(db, *users.list_active())
    await send_personal_digests(db, notifier, users, FakeScores(),
                                prefs_for=lambda uid: prefs())

    assert notifier.sent[0] == ("42", "digest", [])


async def test_each_digest_carries_the_user_s_mail_recap(db, users):
    owner(users, chat_id="42")
    member(users, "bob@example.com", chat_id="77")
    notifier = RecordingNotifier()

    mark_saved(db, *users.list_active())
    await send_personal_digests(db, notifier, users, FakeScores(),
                                prefs_for=lambda uid: prefs())

    assert sorted(notifier.chats("recap")) == ["42", "77"]


async def test_a_blocked_user_does_not_cost_the_others_their_digest(db, users):
    boss = owner(users, chat_id="42")
    member(users, "bob@example.com", chat_id="77")
    scores = FakeScores(pending={boss.id: [(make_job(), {"score": 60})]})
    notifier = RecordingNotifier(fail={"42": Forbidden("blocked")})

    mark_saved(db, *users.list_active())
    await send_personal_digests(db, notifier, users, scores,
                                prefs_for=lambda uid: prefs())

    assert notifier.chats("digest") == ["77"]
    assert scores.notified.get(boss.id, set()) == set()


async def test_a_paused_user_gets_no_digest(db, users):
    boss = owner(users, chat_id="42")
    set_paused(db, boss.id, True)
    notifier = RecordingNotifier()

    await send_personal_digests(db, notifier, users, FakeScores(),
                                prefs_for=lambda uid: prefs())

    assert notifier.sent == []


def test_the_owner_channel_follows_the_owner_s_current_chat(db, users):
    owner(users, chat_id="42")
    notifier = RecordingNotifier()

    assert owner_channel(notifier, users).chat_id == "42"
    users.set_chat_id(OWNER_USER_ID, "43")
    assert owner_channel(notifier, users).chat_id == "43"


async def test_the_historical_digest_goes_to_the_owner_with_his_pause(db, users):
    owner(users, chat_id="42")
    set_paused(db, OWNER_USER_ID, True)
    calls = []

    async def history(db_, channel, search, paused):
        calls.append((channel.chat_id, paused))

    await run_digest(db, RecordingNotifier(), users, FakeScores(),
                     SimpleNamespace(multi_user_scoring=False),
                     legacy_digest=history)

    assert calls == [("42", True)]


async def test_personal_digests_replace_the_historical_one(db, users):
    owner(users, chat_id="42")
    calls = []
    notifier = RecordingNotifier()

    async def history(db_, channel, search, paused):
        calls.append(channel.chat_id)

    mark_saved(db, *users.list_active())
    await run_digest(db, notifier, users, FakeScores(),
                     SimpleNamespace(multi_user_scoring=True),
                     legacy_digest=history, prefs_for=lambda uid: prefs())

    assert calls == []
    assert notifier.chats("digest") == ["42"]


async def test_no_historical_digest_without_an_owner_chat(db, users):
    owner(users, chat_id=None)
    calls = []

    async def history(db_, channel, search, paused):
        calls.append(channel.chat_id)

    await run_digest(db, RecordingNotifier(), users, FakeScores(),
                     SimpleNamespace(multi_user_scoring=False),
                     legacy_digest=history)

    assert calls == []


async def test_operating_messages_reach_every_linked_admin(db, users):
    owner(users, chat_id="42")
    member(users, "admin2@example.com", chat_id="88", admin=True)
    member(users, "bob@example.com", chat_id="77")
    member(users, "admin3@example.com", admin=True)          # not linked
    notifier = RecordingNotifier()

    await CycleChannel(notifier, db, users, multi_user=False).send_source_event(
        "dead", "greenhouse:x", "404", [])

    assert sorted(notifier.chats("source")) == ["42", "88"]


async def test_a_paused_admin_is_spared_operating_messages(db, users):
    owner(users, chat_id="42")
    set_paused(db, OWNER_USER_ID, True)
    notifier = RecordingNotifier()

    await CycleChannel(notifier, db, users, multi_user=False).send_health([])

    assert notifier.sent == []


async def test_an_admin_who_blocked_the_bot_does_not_silence_the_others(db, users):
    owner(users, chat_id="42")
    member(users, "admin2@example.com", chat_id="88", admin=True)
    notifier = RecordingNotifier(fail={"42": Forbidden("blocked")})

    await CycleChannel(notifier, db, users, multi_user=False).send_health([])

    assert notifier.chats("health") == ["88"]


async def test_the_historical_alert_goes_to_the_owner_only(db, users):
    owner(users, chat_id="42")
    member(users, "admin2@example.com", chat_id="88", admin=True)
    notifier = RecordingNotifier()

    await CycleChannel(notifier, db, users, multi_user=False).send_alert(make_job())

    assert notifier.chats("alert") == ["42"]


async def test_with_personal_scores_the_cycle_alert_stays_silent(db, users):
    """Alerts go out after the cycle, once user_job_scores is written."""
    owner(users, chat_id="42")
    notifier = RecordingNotifier()

    await CycleChannel(notifier, db, users, multi_user=True).send_alert(make_job())

    assert notifier.sent == []


async def test_an_unlinked_owner_makes_the_cycle_alert_fail_loudly(db, users):
    """run_collect_cycle only marks the job as alerted after a successful send:
    raising leaves it to the digest instead of consuming it without showing it."""
    owner(users, chat_id=None)

    with pytest.raises(NoChatLinked):
        await CycleChannel(RecordingNotifier(), db, users,
                           multi_user=False).send_alert(make_job())


async def test_a_followed_company_alerts_whatever_the_score(db, users):
    """The star on a company: its new offers are news, even below the threshold."""
    from src import user_prefs
    boss = owner(users, chat_id="42")
    user_prefs.save(db, boss.id, user_prefs.validate({"companies_watch": ["Algolia"]}))
    followed = make_job(url="https://x/followed", company="Algolia SAS")
    other = make_job(url="https://x/other", company="Ailleurs")
    scores = FakeScores(pending={boss.id: [(followed, {"score": 40}), (other, {"score": 40})]})
    notifier = RecordingNotifier()
    await send_personal_alerts(db, notifier, users, scores, prefs_for=lambda uid: prefs(alert=80))
    assert [job.id for _, kind, job in notifier.sent if kind == "alert"] == [followed.id]


def test_company_followed_matches_like_liked_companies():
    from src.preferences import company_followed
    assert company_followed(make_job(company="Decathlon Digital"), ["decathlon"])
    assert not company_followed(make_job(company="Oxylane Decathlon"), ["decathlon"])
    assert not company_followed(make_job(company="Decathlon"), [])
