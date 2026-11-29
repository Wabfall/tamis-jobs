"""Wiring of email tracking: what a cycle triggers, and when.

The pipeline returns a `MailOutcome` and notifies nothing itself. These tests
hold the intended split: what calls for an action goes out right away, the rest
waits for the 8 a.m. recap.
"""
from types import SimpleNamespace

import pytest

from src import main as main_module
from src.config import MailConfig
from src.mail.pipeline import MailOutcome
from src.main import (build_gmail_client, mail_startup_line, run_mail_sync,
                      send_daily_digest)


def _entry(message_id: str, status: str) -> dict:
    return {
        "message_id": message_id, "job_id": "j-" + message_id,
        "status": status, "intent": status, "title": "Data Engineer",
        "company": "ACME", "subject": "Suite", "sender": "rh@acme.com",
    }


class StubNotifier:
    """Counts the sends, and can fail on command."""

    def __init__(self, explode_on: set[str] | None = None):
        self.applied: list[dict] = []
        self.proposed: list[dict] = []
        self.recaps: list[list[dict]] = []
        self.digests: list[list] = []
        self._explode = explode_on or set()

    async def send_mail_applied(self, entry):
        self._can_fail(entry)
        self.applied.append(entry)

    async def send_mail_proposal(self, entry):
        self._can_fail(entry)
        self.proposed.append(entry)

    async def send_mail_recap(self, rows):
        self.recaps.append(rows)
        return bool(rows)

    async def send_digest(self, candidates, limit):
        self.digests.append(list(candidates))
        return list(candidates)[:limit]

    def _can_fail(self, entry):
        if entry["message_id"] in self._explode:
            raise RuntimeError("Telegram injoignable")


@pytest.fixture
def notifier():
    return StubNotifier()


@pytest.fixture
def cycle(monkeypatch):
    """Replaces the cycle with a stub that records its arguments."""
    calls = []

    def _ask(outcome=None, error=None):
        async def _fake(db, gmail, llm, senders, catchup_days=3, limit=50, *,
                        user_id):
            calls.append({"senders": senders, "catchup_days": catchup_days,
                           "limit": limit, "user_id": user_id})
            if error is not None:
                raise error
            return outcome or MailOutcome()

        monkeypatch.setattr(main_module, "run_mail_cycle", _fake)
        return calls

    return _ask


async def test_an_interview_is_announced_at_once(notifier, cycle):
    cycle(MailOutcome(applied=[_entry("m1", "interview")]))

    await run_mail_sync(None, None, None, notifier, MailConfig(), paused=False)

    assert [e["message_id"] for e in notifier.applied] == ["m1"]


async def test_an_acknowledgement_waits_for_the_recap(notifier, cycle):
    """An acknowledgement per email would make the bot inaudible."""
    cycle(MailOutcome(applied=[_entry("m1", "acknowledged"),
                               _entry("m2", "rejected")]))

    await run_mail_sync(None, None, None, notifier, MailConfig(), paused=False)

    assert notifier.applied == []


async def test_each_proposal_is_asked_exactly_once(notifier, cycle):
    cycle(MailOutcome(proposed=[_entry("m1", "rejected"),
                                _entry("m2", "interview")]))

    await run_mail_sync(None, None, None, notifier, MailConfig(), paused=False)

    assert [e["message_id"] for e in notifier.proposed] == ["m1", "m2"]
    assert notifier.applied == []


async def test_a_paused_bot_does_not_even_open_the_mailbox(notifier, cycle):
    """When paused, the cycle does not run at all.

    Running it without notifying would consume the questions: the event would
    be recorded with its intent, `_handle` would short-circuit on it at the
    next cycle, and the proposal would never be asked — yet the Telegram
    keyboard is the only place where it is answered. Like the digest, which
    returns before marking: the pause defers, it does not discard.
    """
    calls = cycle(MailOutcome(applied=[_entry("m1", "interview")],
                               proposed=[_entry("m2", "rejected")]))

    outcome = await run_mail_sync(None, None, None, notifier, MailConfig(),
                                  paused=True)

    assert calls == []
    assert notifier.applied == [] and notifier.proposed == []
    assert outcome.applied == [] and outcome.proposed == []


async def test_a_failed_notification_does_not_abandon_the_next_ones(cycle):
    """Losing one message on display is annoying; losing the next three would
    be more so."""
    notifier = StubNotifier(explode_on={"m1"})
    cycle(MailOutcome(applied=[_entry("m1", "interview"),
                               _entry("m2", "interview")],
                      proposed=[_entry("m3", "rejected")]))

    await run_mail_sync(None, None, None, notifier, MailConfig(),
                        paused=False)

    assert [e["message_id"] for e in notifier.applied] == ["m2"]
    assert [e["message_id"] for e in notifier.proposed] == ["m3"]


async def test_the_cycle_is_given_the_configured_window(notifier, cycle):
    calls = cycle()
    config = MailConfig(senders=["free-work.com"], catchup_days=7,
                        batch_size=10)

    await run_mail_sync(None, None, None, notifier, config, paused=False)

    assert calls == [{"senders": ["free-work.com"], "catchup_days": 7,
                       "limit": 10, "user_id": 1}]


class StubDb:
    def __init__(self, events=None):
        self.events = events or []
        self.requested = []
        self.digested = []

    def get_digest_candidates(self, threshold):
        return []

    def mark_digested(self, ids):
        self.digested.append(ids)

    def get_email_events_decided_since(self, hours=24, *, user_id):
        self.requested.append((hours, user_id))
        return self.events


async def test_the_morning_digest_carries_the_mail_recap(notifier):
    db = StubDb([{"message_id": "m1", "intent": "rejection"}])
    search = SimpleNamespace(digest_threshold=55, digest_size=5)

    await send_daily_digest(db, notifier, search, paused=False)

    assert db.requested == [(24, 1)]
    assert notifier.recaps == [[{"message_id": "m1", "intent": "rejection"}]]


async def test_the_recap_follows_when_a_mail_was_processed(notifier,
                                                           tmp_path):
    """Received 30 h ago, processed an hour ago: a catch-up after an outage,
    where the email arrives at 7:30 and is picked up at 8:30. Filtering on
    reception would make it fall between two recaps — set on its own, never
    told."""
    from datetime import datetime, timedelta, timezone

    from src.database import Database

    db = Database(str(tmp_path / "recap.db"))
    current_time = datetime.now(timezone.utc)
    db.record_email_event(
        message_id="tardif", thread_id="t1",
        received_at=current_time - timedelta(hours=30),
        sender="rh@acme.com", subject="Votre candidature", job_id="j1",
        intent="rejection", confidence="high", applied=True,
        decided_at=current_time - timedelta(hours=1),
     user_id=1)
    db.record_email_event(
        message_id="ancien", thread_id="t2",
        received_at=current_time - timedelta(hours=30),
        sender="rh@acme.com", subject="Votre candidature", job_id="j2",
        intent="rejection", confidence="high", applied=True,
        decided_at=current_time - timedelta(hours=29),
     user_id=1)
    search = SimpleNamespace(digest_threshold=55, digest_size=5)

    await send_daily_digest(db, notifier, search, paused=False)

    recaps = [[r["message_id"] for r in rows] for rows in notifier.recaps]
    assert recaps == [["tardif"]]


async def test_a_paused_morning_says_nothing_about_mail(notifier):
    db = StubDb([{"message_id": "m1", "intent": "rejection"}])
    search = SimpleNamespace(digest_threshold=55, digest_size=5)

    await send_daily_digest(db, notifier, search, paused=True)

    assert notifier.recaps == []


async def test_a_failing_recap_does_not_spoil_the_digest(notifier):
    """The digest has already left and is already marked: raising here would
    catch nothing up and would end the morning on an error trace."""

    async def _explode(rows):
        raise RuntimeError("Telegram injoignable")

    notifier.send_mail_recap = _explode
    db = StubDb([{"message_id": "m1", "intent": "rejection"}])
    search = SimpleNamespace(digest_threshold=55, digest_size=5)

    await send_daily_digest(db, notifier, search, paused=False)

    assert db.digested == [[]]


def test_the_task_is_not_even_registered_without_the_secrets():
    """`main()` cannot be tested without Telegram or OpenRouter: this property
    is therefore read in the source, like tests/test_no_public_bind.py. Without
    the three secrets, the task must not exist — not even idling.

    The whole expression is pinned: `gmail.configured` alone stayed true with
    `_mail if not gmail.configured else None`, i.e. the exact opposite of what
    this test promises.
    """
    from pathlib import Path

    source = Path("src/main.py").read_text(encoding="utf-8")
    call = source.split("build_scheduler(")[1].split(")")[0]
    assert "_mail if mail_on else None" in call
    # Quarter, project 3: a connected account is a mailbox too.
    assert "mail_on = gmail.configured or gmail_app is not None" in source
    assert "mail_hours=config.mail.sync_hours" in call


def test_each_secret_is_read_from_the_variable_that_carries_it():
    """A typo in a variable name would disable tracking with a green suite, and
    swapping two secrets would break it in production. Private attributes are
    looked at here because it is the only place where this mapping shows."""
    gmail = build_gmail_client({
        "GMAIL_CLIENT_ID": "id", "GMAIL_CLIENT_SECRET": "secret",
        "GMAIL_REFRESH_TOKEN": "jeton",
    })

    assert gmail.configured
    assert (gmail._client_id, gmail._client_secret, gmail._refresh_token) \
        == ("id", "secret", "jeton")


def test_a_missing_secret_leaves_the_client_unconfigured():
    gmail = build_gmail_client({"GMAIL_CLIENT_ID": "id",
                                "GMAIL_CLIENT_SECRET": "secret"})
    assert not gmail.configured


def test_the_startup_line_names_only_what_is_missing():
    """Naming all three whatever happens does not say which one is missing:
    that is precisely the diagnosis one comes looking for in this log."""
    row = mail_startup_line({"GMAIL_CLIENT_ID": "id"}, sync_hours=1)

    assert "GMAIL_CLIENT_SECRET" in row and "GMAIL_REFRESH_TOKEN" in row
    assert "GMAIL_CLIENT_ID" not in row


def test_the_startup_line_says_the_cadence_when_the_follow_up_is_on():
    """Without a trace on the nominal path, "it works" and "the token is
    revoked" are indistinguishable at startup."""
    row = mail_startup_line({
        "GMAIL_CLIENT_ID": "id", "GMAIL_CLIENT_SECRET": "secret",
        "GMAIL_REFRESH_TOKEN": "jeton",
    }, sync_hours=3)

    assert "3" in row
    assert "desactive" not in row


def test_the_startup_line_is_the_one_the_journal_gets():
    """The two functions above are only worth something if `main()` calls them."""
    from pathlib import Path

    source = Path("src/main.py").read_text(encoding="utf-8")
    assert "build_gmail_client(os.environ)" in source
    assert "mail_startup_line(os.environ, config.mail.sync_hours)" in source
