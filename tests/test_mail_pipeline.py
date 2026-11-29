"""The only module that writes, and the only one that can lie lastingly.

A principle shared by all these tests: when in doubt, nothing is written. Late
tracking catches up at the next cycle; wrong tracking is discovered too late,
and only because an interview was missed.
"""
import re
from datetime import datetime, timedelta, timezone

import pytest

from src.database import Database
from src.mail.gmail import Email, GmailUnavailable
from src.mail.pipeline import INDEX_LAG, MAX_PAGES, SYNC_KEY, apply_proposal, \
    dismiss_proposal, run_mail_cycle
from src.pause import is_paused, set_paused
from src.users import user_state_key
from tests.conftest import make_job
from tests.user_fixtures import make_user

# Account no. 1's mail reading window, the one existing tests read.
OWNER_SYNC = user_state_key(1, SYNC_KEY)

# The emails' time, relative and not frozen: `set_application_status`
# timestamps with the real clock, and attachment sets aside any email older
# than the application's last movement. A hard-coded date would pass on the day
# it is written, then let every test succeed empty — without a word — from the
# next day on. The hour ahead removes any window of uncertainty.
NOW = datetime.now(timezone.utc) + timedelta(hours=1)


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "pipeline.db"))


class FakeGmail:
    """A pocket Gmail: a corpus, and the query's bounds honoured.

    It does not replay pages written in advance — it filters on `after:` and
    `before:`, returns the most recent first and caps like the real one.
    Pagination is then checked on what was read, not on a string equality with
    a formula retyped in the test.
    """
    configured = True

    def __init__(self, emails=(), error=None, page_size=None,
                 failing_call=1, unreadable=()):
        self._corpus = list(emails)
        self._error = error
        # The transport's cap, when it is lower than the `limit` asked: it is
        # what makes the truncation.
        self._page_size = page_size
        self._failing_call = failing_call
        # Emails the list announces and the reading does not return: the real
        # client skips them one by one. A page can therefore come back empty
        # while emails remained behind.
        self._unreadable = set(unreadable)
        self.truncated = False
        self.calls = []

    @staticmethod
    def _bound(query: str, name: str) -> int | None:
        found = re.search(rf"\b{name}:(\d+)", query)
        return int(found.group(1)) if found else None

    async def fetch(self, query, limit=50):
        self.calls.append(query)
        if self._error and len(self.calls) == self._failing_call:
            raise self._error

        after, before = self._bound(query, "after"), self._bound(query, "before")
        designated = [
            email for email in self._corpus
            if (after is None or email.received_at.timestamp() > after)
            and (before is None or email.received_at.timestamp() < before)
        ]
        designated.sort(key=lambda email: email.received_at, reverse=True)
        cap = min(limit, self._page_size or limit)
        # The real client resets the flag on each reading.
        self.truncated = len(designated) > cap
        return [email for email in designated[:cap]
                if email.message_id not in self._unreadable]


class FakeLLM:
    def __init__(self, *replies):
        self._replies = list(replies)
        self.calls = 0

    async def classify_email(self, sender, subject, body, *, user_id=None):
        self.calls += 1
        if not self._replies:
            return None
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            # A 429, a timeout, a dropped connection: the client only retries
            # the JSON, everything else goes up to here.
            raise reply
        return reply


def _mail(message_id="m1", subject="Data Engineer chez Qonto",
          sender="jobs@qonto.com", body="Bonjour.", received_at=NOW):
    return Email(message_id=message_id, thread_id="t1", sender=sender,
                 subject=subject, body=body, received_at=received_at)


def _application(db, status="sent", company="Qonto", title="Data Engineer",
                 url="https://o/1"):
    job = make_job(company=company, title=title, url=url, score=80)
    db.save(job, filter_reason=None)
    if status:
        db.set_application_status(job.id, status, user_id=1)
    return job


async def _cycle(db, emails=(), replies=(), error=None):
    return await run_mail_cycle(
        db, FakeGmail(emails, error), FakeLLM(*replies),
        senders=["free-work.com"],
     user_id=1)


# --- what writes itself ------------------------------------------------------

async def test_a_clear_rejection_moves_the_status_on_its_own(db):
    job = _application(db)

    outcome = await _cycle(
        db, [_mail()], [{"intent": "rejection", "confidence": "high"}])

    assert db.get_application_status(job.id, user_id=1) == "rejected"
    assert [e["status"] for e in outcome.applied] == ["rejected"]


async def test_the_same_mail_is_processed_once(db):
    """`message_id` as primary key: two passes, one write — whatever the number
    of restarts."""
    job = _application(db)
    await _cycle(db, [_mail()], [{"intent": "acknowledgement",
                                  "confidence": "high"}])
    db.set_application_status(job.id, "interview", user_id=1)

    llm = FakeLLM({"intent": "acknowledgement", "confidence": "high"})
    await run_mail_cycle(db, FakeGmail([_mail()]), llm, senders=[], user_id=1)

    assert llm.calls == 0                       # no second model call
    assert db.get_application_status(job.id, user_id=1) == "interview"


# --- what does not move back -------------------------------------------------

async def test_an_acknowledgement_after_an_interview_changes_nothing(db):
    """The automatic acknowledgement often arrives after the invitation.
    Letting it demote would destroy what the user entered."""
    job = _application(db, status="interview")

    outcome = await _cycle(db, [_mail()], [{"intent": "acknowledgement",
                                            "confidence": "high"}])

    assert db.get_application_status(job.id, user_id=1) == "interview"
    # And the question does not go out either: "move back to acknowledgement of
    # receipt?" is not a question one asks someone.
    assert outcome.proposed == []
    assert db.get_pending_mail_ids(user_id=1) == []


async def test_an_unsure_mail_that_could_change_nothing_asks_nothing(db):
    """Doubt is not enough to ask a question: a yes must also change something.
    An uncertain acknowledgement on an application already at interview would
    ask "would move to Acknowledgement of receipt?", and ✅ would then answer
    "Nothing set"."""
    job = _application(db, status="interview")

    outcome = await _cycle(db, [_mail()], [{"intent": "acknowledgement",
                                            "confidence": "low"}])

    assert db.get_application_status(job.id, user_id=1) == "interview"
    assert outcome.proposed == []
    assert db.get_pending_mail_ids(user_id=1) == []
    event = db.get_email_event("m1", user_id=1)
    assert event["intent"] == "acknowledgement"
    assert event["decided_at"]


async def test_a_rejection_after_an_interview_is_accepted(db):
    """The only downward transition allowed."""
    job = _application(db, status="interview")

    await _cycle(db, [_mail()], [{"intent": "rejection",
                                 "confidence": "high"}])

    assert db.get_application_status(job.id, user_id=1) == "rejected"


# --- what is asked -----------------------------------------------------------

async def test_a_low_confidence_classification_writes_nothing(db):
    job = _application(db)

    outcome = await _cycle(db, [_mail()], [{"intent": "rejection",
                                            "confidence": "low"}])

    assert db.get_application_status(job.id, user_id=1) == "sent"
    assert len(outcome.proposed) == 1
    assert outcome.proposed[0]["status"] == "rejected"
    # The question stays open until it is answered: recorded without a
    # decision, that is what will make the bot ask it again.
    assert db.get_pending_mail_ids(user_id=1) == [job.id]


async def test_a_low_confidence_match_writes_nothing(db):
    """The intermediary publishes under its own name: a single signal, so a
    question — not a crooked write."""
    job = _application(db, company="Qonto")

    outcome = await _cycle(
        db, [_mail(sender="no-reply@free-work.com",
                   subject="Data Engineer — votre candidature")],
        [{"intent": "rejection", "confidence": "high"}])

    assert db.get_application_status(job.id, user_id=1) == "sent"
    assert len(outcome.proposed) == 1


async def test_two_applications_at_the_same_employer_are_never_guessed(db):
    job_a = _application(db, url="https://o/1")
    job_b = _application(db, url="https://o/2")

    outcome = await _cycle(db, [_mail()], [{"intent": "rejection",
                                            "confidence": "high"}])

    assert db.get_application_status(job_a.id, user_id=1) == "sent"
    assert db.get_application_status(job_b.id, user_id=1) == "sent"
    assert len(outcome.proposed) == 1


async def test_two_employers_claimed_by_one_mail_are_never_guessed(db):
    """A single candidate, or nothing: even supported on one side, an email
    designating two applications moves neither forward.

    The best supported application is proposed, not written — it is the only
    place in the chain where being wrong is both silent and lasting.
    """
    other = _application(db, company="Alan", url="https://o/2")
    qonto = _application(db, company="Qonto", url="https://o/1")

    outcome = await _cycle(db, [_mail()], [{"intent": "rejection",
                                            "confidence": "high"}])

    assert db.get_application_status(qonto.id, user_id=1) == "sent"
    assert db.get_application_status(other.id, user_id=1) == "sent"
    assert [e["job_id"] for e in outcome.proposed] == [qonto.id]


async def test_the_question_names_the_best_supported_application(db):
    """Ask, yes — but naming the best supported application.

    The one the title designates, not the neighbour the email only brushes
    against through the employer's name. The question carries what it needs to
    be read without going back to the database: title and company included.
    """
    _application(db, title="Machine Learning Engineer", url="https://o/2")
    aimed = _application(db, title="Data Engineer", url="https://o/1")

    outcome = await _cycle(
        db, [_mail(sender="rh@ailleurs.fr")],
        [{"intent": "rejection", "confidence": "low"}])

    assert [(e["job_id"], e["title"], e["company"]) for e in outcome.proposed] \
        == [(aimed.id, "Data Engineer", "Qonto")]


# --- particular cases --------------------------------------------------------

async def test_a_known_offer_without_an_application_gets_one(db):
    """One applies from one's phone: the email fills the tracking."""
    job = _application(db, status=None)

    await _cycle(db, [_mail()], [{"intent": "interview",
                                  "confidence": "high"}])

    assert db.get_application_status(job.id, user_id=1) == "interview"


async def test_an_unmatched_mail_is_logged_with_its_sender(db):
    """The trace that will tell which senders the query is missing."""
    _application(db)

    outcome = await _cycle(
        db, [_mail(sender="pub@ailleurs.fr", subject="Promotion",
                   body="Rien a voir.")],
        [{"intent": "rejection", "confidence": "high"}])

    assert outcome.unmatched == 1
    assert db.get_unmatched_emails(user_id=1)[0]["sender"] == "pub@ailleurs.fr"
    assert db.get_email_event("m1", user_id=1)["intent"] is None


async def test_an_other_intent_touches_no_status(db):
    job = _application(db)

    outcome = await _cycle(db, [_mail()], [{"intent": "other",
                                            "confidence": "high"}])

    assert db.get_application_status(job.id, user_id=1) == "sent"
    assert outcome.proposed == []
    assert outcome.classified == 1
    event = db.get_email_event("m1", user_id=1)
    assert event["intent"] == "other"
    # Settled, and not pending: an `other` is a decision, it will be neither
    # asked again nor read again.
    assert event["decided_at"]


# --- failures ----------------------------------------------------------------

async def test_an_unreachable_gmail_does_not_move_the_window(db):
    """The window catches up on its own at the next cycle, no loss."""
    _application(db)
    db.set_state(OWNER_SYNC, NOW.isoformat())

    await _cycle(db, error=GmailUnavailable("jeton refuse"))

    assert db.get_state(OWNER_SYNC) == NOW.isoformat()


async def test_a_breakdown_on_a_later_page_keeps_what_the_first_one_posted(db):
    """The failure arrives in the middle of the catch-up: what the pages read
    set stays set and is still to be announced, and the window does not move."""
    job = _application(db)
    bound = (NOW - timedelta(days=1)).isoformat()
    db.set_state(OWNER_SYNC, bound)
    gmail = FakeGmail(_corpus(3), page_size=2,
                      error=GmailUnavailable("quota", status=429),
                      failing_call=2)

    outcome = await run_mail_cycle(
        db, gmail, FakeLLM({"intent": "rejection", "confidence": "high"}),
        senders=["free-work.com"], user_id=1)

    assert [e["status"] for e in outcome.applied] == ["rejected"]
    assert db.get_application_status(job.id, user_id=1) == "rejected"
    assert len(gmail.calls) == 2
    assert db.get_state(OWNER_SYNC) == bound


async def test_a_mail_the_model_could_not_reach_is_taken_up_again(db):
    """A model transport failure only costs one email, not the cycle.

    Letting the error out would take the `outcome` with it, so the announcement
    of the statuses this cycle has just set: set, never told, and nothing in
    the database to catch up.
    """
    job = _application(db)
    recent, earlier = _corpus(2)
    llm = FakeLLM(RuntimeError("429 Too Many Requests"),
                  {"intent": "rejection", "confidence": "high"})

    outcome = await run_mail_cycle(db, FakeGmail([recent, earlier]), llm,
                                   senders=["free-work.com"], user_id=1)

    assert [e["message_id"] for e in outcome.applied] == [earlier.message_id]
    assert db.get_application_status(job.id, user_id=1) == "rejected"
    # Nothing recorded for the skipped email, and the window sits just before
    # it: the next cycle will present it to the model again.
    assert db.get_email_event(recent.message_id, user_id=1) is None
    assert db.get_state(OWNER_SYNC) == \
        (recent.received_at - timedelta(seconds=1)).isoformat()


async def test_two_skipped_mails_bring_the_window_back_to_the_older_one(db):
    """The window sits before the oldest of the skipped emails.

    Stopping at the most recent would leave the other behind it — and that one,
    precisely, would never be seen again.
    """
    _application(db)
    recent, earlier = _corpus(2)
    llm = FakeLLM(RuntimeError("429 Too Many Requests"),
                  RuntimeError("429 Too Many Requests"))

    await run_mail_cycle(db, FakeGmail([recent, earlier]), llm,
                         senders=["free-work.com"], user_id=1)

    assert db.get_state(OWNER_SYNC) == \
        (earlier.received_at - timedelta(seconds=1)).isoformat()


async def test_a_cycle_that_read_nothing_leaves_room_for_late_indexing(db):
    """Gmail does not index instantly: setting the window to the current time
    would push an email arrived one second too early out of the next `after:` —
    the only loss nothing catches up."""
    _application(db)

    await _cycle(db)                         # the mailbox returned nothing

    window = datetime.fromisoformat(db.get_state(OWNER_SYNC))
    current_time = datetime.now(timezone.utc)
    assert current_time - INDEX_LAG - timedelta(minutes=1) < window \
        <= current_time - INDEX_LAG


async def test_a_silent_model_leaves_the_mail_to_be_classified_again(db):
    _application(db)

    await _cycle(db, [_mail()], [])          # the model returns nothing

    assert db.get_email_event("m1", user_id=1)["intent"] is None


async def test_a_mail_left_unclassified_is_taken_up_again(db):
    """Without an intent, the row exists for the trace — but it does not bury
    the email: the next cycle presents it to the model again."""
    job = _application(db)
    await _cycle(db, [_mail()], [])

    await _cycle(db, [_mail()], [{"intent": "rejection",
                                  "confidence": "high"}])

    assert db.get_application_status(job.id, user_id=1) == "rejected"


async def test_an_unusable_answer_on_an_older_mail_is_asked_again(db):
    """An unusable answer is no better than an unreachable model.

    The more recent email, though, is classified: with nothing to hold it back,
    the window would sit on it, and the next `after:` would no longer bring
    back the old one — invisible everywhere, neither pending nor unmatched.
    """
    job = _application(db)
    recent, earlier = _corpus(2)
    await run_mail_cycle(
        db, FakeGmail([recent, earlier]),
        FakeLLM({"intent": "other", "confidence": "high"}, None),
        senders=["free-work.com"], user_id=1)

    llm = FakeLLM({"intent": "rejection", "confidence": "high"})
    await run_mail_cycle(db, FakeGmail([recent, earlier]), llm,
                         senders=["free-work.com"], user_id=1)

    assert llm.calls == 1
    assert db.get_email_event(earlier.message_id, user_id=1)["intent"] == "rejection"
    assert db.get_application_status(job.id, user_id=1) == "rejected"


async def test_an_illegible_window_does_not_stop_the_cycle(db):
    """A corrupted lower bound falls back on the catch-up: reading a few emails
    again costs nothing, idempotency sets them aside. Raising does."""
    job = _application(db)
    db.set_state(OWNER_SYNC, "hier matin")

    await _cycle(db, [_mail()], [{"intent": "rejection",
                                  "confidence": "high"}])

    assert db.get_application_status(job.id, user_id=1) == "rejected"
    assert db.get_state(OWNER_SYNC) == NOW.isoformat()


async def test_an_unconfigured_gmail_is_never_called(db):
    """Without the three secrets, the task consults nothing and writes nothing."""
    _application(db)
    gmail = FakeGmail([_mail()])
    gmail.configured = False

    outcome = await run_mail_cycle(db, gmail, FakeLLM(), senders=["x.com"], user_id=1)

    assert gmail.calls == []
    assert db.get_state(OWNER_SYNC) == ""
    assert (outcome.applied, outcome.proposed, outcome.unmatched) == ([], [], 0)


async def test_the_window_advances_to_the_newest_mail(db):
    """A capped cycle must not skip what it did not read: the window follows
    the last email handled, not the current time."""
    _application(db)

    await _cycle(db, [_mail(received_at=NOW)],
                 [{"intent": "other", "confidence": "high"}])

    assert db.get_state(OWNER_SYNC) == NOW.isoformat()


def _corpus(count, start=None, gap=timedelta(minutes=1)):
    """`count` attachable emails, from the most recent to the oldest."""
    start = start or NOW
    return [_mail(message_id=f"m{rank}", received_at=start - rank * gap)
            for rank in range(count)]


def _recorded(db):
    return {row["message_id"] for row in db.get_email_events_since(hours=48, user_id=1)}


async def test_no_mail_is_lost_between_pages(db):
    """The property pagination must hold: everything the query designates ends
    up recorded, whatever the transport's cap was."""
    _application(db)
    corpus = _corpus(5)
    gmail = FakeGmail(corpus, page_size=2)

    await run_mail_cycle(db, gmail, FakeLLM(), senders=["free-work.com"], user_id=1)

    assert _recorded(db) == {email.message_id for email in corpus}
    assert len(gmail.calls) > 1
    assert "before:" in gmail.calls[1]


async def test_a_complete_catch_up_advances_to_the_newest_mail_read(db):
    """The remainder caught up, nothing is pending any more: the window moves
    to the most recent of the emails read, all pages together."""
    _application(db)
    gmail = FakeGmail(_corpus(4), page_size=2)
    # Each email gets an answer: an email the model leaves without a usable
    # answer would hold the window back before it.
    llm = FakeLLM(*[{"intent": "other", "confidence": "high"}] * 4)

    await run_mail_cycle(db, gmail, llm, senders=["free-work.com"], user_id=1)

    assert db.get_state(OWNER_SYNC) == NOW.isoformat()


async def test_two_mails_sharing_a_second_are_both_read(db):
    """The next page keeps the second of the oldest email read.

    A bulk send drops several emails in the same second and the truncation
    sometimes falls in the middle: cutting flush would push the twin out of
    every following page, for good.
    """
    _application(db)
    same_second = NOW - timedelta(minutes=1)
    gmail = FakeGmail(
        [_mail(message_id="m0"),
         _mail(message_id="jumeau-a", received_at=same_second),
         _mail(message_id="jumeau-b", received_at=same_second)],
        page_size=2,
    )

    await run_mail_cycle(db, gmail, FakeLLM(), senders=["free-work.com"], user_id=1)

    assert _recorded(db) == {"m0", "jumeau-a", "jumeau-b"}


async def test_the_page_ceiling_leaves_the_window_where_it_was(db):
    """Always a remainder at the end of the cap: the window does not move.

    The next cycle will take the same path and go one armful further. The
    backlog shrinks; moving forward here would lose it silently.
    """
    _application(db)
    bound = (NOW - timedelta(days=1)).isoformat()
    db.set_state(OWNER_SYNC, bound)
    gmail = FakeGmail(_corpus(12), page_size=2)

    await run_mail_cycle(db, gmail, FakeLLM(), senders=["free-work.com"], user_id=1)

    assert len(gmail.calls) == MAX_PAGES
    assert db.get_state(OWNER_SYNC) == bound


async def test_a_pagination_that_stops_moving_back_stops_asking(db):
    """More emails in a single second than the page holds: the next query would
    be identical to the previous one.

    Without this guard, the cycle spins on the same page — and as the window
    stays frozen, it starts again every hour and forever.
    """
    _application(db)
    bound = (NOW - timedelta(days=1)).isoformat()
    db.set_state(OWNER_SYNC, bound)
    gmail = FakeGmail([_mail(message_id=f"m{rank}") for rank in range(3)],
                      page_size=2)

    await run_mail_cycle(db, gmail, FakeLLM(), senders=["free-work.com"], user_id=1)

    assert len(gmail.calls) == 2
    assert db.get_state(OWNER_SYNC) == bound


async def test_a_mail_seen_again_on_the_next_page_never_reaches_the_model(db):
    """It is what makes resuming affordable: redoing the network requests costs
    a second, redoing the model calls would cost a cycle."""
    _application(db)
    same_second = NOW - timedelta(minutes=1)
    gmail = FakeGmail(
        [_mail(message_id="m0"),
         _mail(message_id="jumeau-a", received_at=same_second),
         _mail(message_id="jumeau-b", received_at=same_second)],
        page_size=2,
    )
    label = {"intent": "other", "confidence": "high"}
    llm = FakeLLM(label, label, label, label)

    await run_mail_cycle(db, gmail, llm, senders=["free-work.com"], user_id=1)

    # Four emails handed over by the transport — the edge email comes back —
    # for three distinct emails, so three calls.
    assert len(gmail.calls) == 2
    assert llm.calls == 3


async def test_a_page_does_not_disqualify_the_pages_behind_it(db):
    """The candidates are those of the start of the cycle, and stay so.

    A page that sets a status timestamps it at that instant: reading the
    candidates again between two pages would set aside the older emails — that
    is every following page — in the name of a movement the cycle itself has
    just recorded. The order of the pages would decide what is read.
    """
    job = _application(db, status=None)
    gmail = FakeGmail([
        _mail(message_id="m0"),
        _mail(message_id="m1", sender="pub@ailleurs.fr", subject="Promotion",
              body="Rien a voir.", received_at=NOW - timedelta(hours=1)),
        _mail(message_id="m2",
              received_at=datetime.now(timezone.utc) - timedelta(hours=2)),
    ], page_size=2)
    llm = FakeLLM({"intent": "acknowledgement", "confidence": "high"},
                  {"intent": "interview", "confidence": "high"})

    await run_mail_cycle(db, gmail, llm, senders=["free-work.com"], user_id=1)

    assert db.get_application_status(job.id, user_id=1) == "interview"


async def test_a_page_that_read_nothing_keeps_its_window(db):
    """The transport skipped every email of the page, and some remained: no
    bound is better than the one already held."""
    _application(db)
    bound = (NOW - timedelta(days=1)).isoformat()
    db.set_state(OWNER_SYNC, bound)
    gmail = FakeGmail(_corpus(2), page_size=1, unreadable=["m0"])

    await run_mail_cycle(db, gmail, FakeLLM(), senders=["free-work.com"], user_id=1)

    assert db.get_state(OWNER_SYNC) == bound


async def test_an_empty_query_never_reaches_gmail(db):
    """Without an open application nor a sender, there is no legitimate query —
    and above all not the one that would bring back the whole mailbox."""
    gmail = FakeGmail([_mail()])

    await run_mail_cycle(db, gmail, FakeLLM(), senders=[], user_id=1)

    assert gmail.calls == []


# --- confirmation ------------------------------------------------------------

async def test_a_confirmed_proposal_posts_its_status(db):
    job = _application(db)
    await _cycle(db, [_mail()], [{"intent": "interview", "confidence": "low"}])

    assert apply_proposal(db, "m1", user_id=1) == (job.id, "interview")
    assert db.get_application_status(job.id, user_id=1) == "interview"
    assert db.get_pending_mail_ids(user_id=1) == []


async def test_a_refused_proposal_writes_nothing_and_stops_asking(db):
    job = _application(db)
    await _cycle(db, [_mail()], [{"intent": "rejection", "confidence": "low"}])

    assert dismiss_proposal(db, "m1", user_id=1) is True
    assert db.get_application_status(job.id, user_id=1) == "sent"
    assert db.get_pending_mail_ids(user_id=1) == []


async def test_a_confirmation_that_arrives_too_late_changes_nothing(db):
    """Between the question and the answer, the user may have moved the
    application forward themselves: monotony also holds for a confirmation."""
    job = _application(db)
    await _cycle(db, [_mail()], [{"intent": "acknowledgement",
                                  "confidence": "low"}])
    db.set_application_status(job.id, "interview", user_id=1)

    assert apply_proposal(db, "m1", user_id=1) is None
    assert db.get_application_status(job.id, user_id=1) == "interview"


async def test_a_refusal_cannot_be_turned_into_a_confirmation_later(db):
    """A Telegram keyboard stays tappable forever.

    One refuses on Monday, scrolls up the thread on Thursday, taps "Confirm" by
    mistake: without a guard, the rejection gets written on a live application
    against an explicit no.
    """
    job = _application(db)
    await _cycle(db, [_mail()], [{"intent": "rejection", "confidence": "low"}])
    assert dismiss_proposal(db, "m1", user_id=1) is True

    assert apply_proposal(db, "m1", user_id=1) is None
    assert db.get_application_status(job.id, user_id=1) == "sent"


async def test_a_second_tap_on_a_confirmed_proposal_changes_nothing(db):
    """Including on the email's row: a status set was set, and `applied` must
    not say the opposite because someone tapped twice."""
    job = _application(db)
    await _cycle(db, [_mail()], [{"intent": "interview", "confidence": "low"}])
    assert apply_proposal(db, "m1", user_id=1) == (job.id, "interview")

    assert apply_proposal(db, "m1", user_id=1) is None
    assert db.get_application_status(job.id, user_id=1) == "interview"
    assert db.get_email_event("m1", user_id=1)["applied"] == 1


async def test_a_vanished_offer_is_never_confirmed(db):
    """The offer disappeared between the question and the answer: setting the
    status would create an application no view shows — `get_pipeline` joins on
    `jobs` — and it would be confirmed to the user."""
    job = _application(db)
    await _cycle(db, [_mail()], [{"intent": "interview", "confidence": "low"}])
    db.forget(job.id)

    assert apply_proposal(db, "m1", user_id=1) is None
    assert db.get_application_status(job.id, user_id=1) == "sent"


async def test_confirming_an_unknown_mail_is_harmless(db):
    assert apply_proposal(db, "jamais-vu", user_id=1) is None
    assert dismiss_proposal(db, "jamais-vu", user_id=1) is False


async def test_a_confirmation_cannot_be_turned_into_a_refusal_later(db):
    """The exact counterpart of `test_a_refusal_cannot_be_turned_into_a_...`.

    One confirms, the status is set, the message and its keyboard stay in the
    thread; ten minutes later one changes one's mind and taps "Ignore". Nothing
    is undone — on purpose, `applied` never moves back — but the function must
    say so, otherwise the caller announces a dismissal the database
    contradicts.
    """
    job = _application(db)
    await _cycle(db, [_mail()], [{"intent": "interview", "confidence": "low"}])
    assert apply_proposal(db, "m1", user_id=1) == (job.id, "interview")

    assert dismiss_proposal(db, "m1", user_id=1) is False
    assert db.get_application_status(job.id, user_id=1) == "interview"
    assert db.get_email_event("m1", user_id=1)["applied"] == 1


async def test_a_second_refusal_is_not_a_fresh_one(db):
    """Nothing broken, but nothing new either: the question was closed."""
    _application(db)
    await _cycle(db, [_mail()], [{"intent": "rejection", "confidence": "low"}])
    assert dismiss_proposal(db, "m1", user_id=1) is True

    assert dismiss_proposal(db, "m1", user_id=1) is False


async def test_apply_proposal_refuses_another_users_message_id(db):
    """The only authorisation behaviour of this task: a `message_id` only
    belongs to the mailbox that read it. Without this guard, `apply_proposal`
    would set a status on another account's application."""
    b = make_user(db)
    job = _application(db)
    await _cycle(db, [_mail()], [{"intent": "interview", "confidence": "low"}])

    assert apply_proposal(db, "m1", user_id=b.id) is None
    assert db.get_application_status(job.id, user_id=1) == "sent"
    assert db.get_email_event("m1", user_id=1)["decided_at"] is None


async def test_dismiss_proposal_refuses_another_users_message_id(db):
    b = make_user(db)
    job = _application(db)
    await _cycle(db, [_mail()], [{"intent": "rejection", "confidence": "low"}])

    assert dismiss_proposal(db, "m1", user_id=b.id) is False
    assert db.get_application_status(job.id, user_id=1) == "sent"
    assert db.get_email_event("m1", user_id=1)["decided_at"] is None


# --- pause and window per user (Task 11) -------------------------------------

def test_the_pause_is_personal(db):
    b = make_user(db)
    set_paused(db, 1, True)

    assert is_paused(db, 1) is True
    assert is_paused(db, b.id) is False

    set_paused(db, 1, False)
    assert is_paused(db, 1) is False


async def test_each_user_has_his_own_sync_window(db):
    b = make_user(db)
    bound = (NOW - timedelta(days=1)).isoformat()
    db.set_state(user_state_key(1, SYNC_KEY), bound)

    await run_mail_cycle(db, FakeGmail(), llm=None, senders=["acme.com"],
                         user_id=b.id)

    assert db.get_state(user_state_key(1, SYNC_KEY)) == bound
    assert db.get_state(user_state_key(b.id, SYNC_KEY)) != ""


async def test_the_migrated_cursor_is_the_one_gmail_actually_receives(
        tmp_path, monkeypatch):
    """The risk the plan names is not the value in `state`, it is the window
    really sent to Gmail: a shifted `after:` would read months of emails again,
    or skip some forever."""
    from src import migrations
    path = str(tmp_path / "ancienne.db")
    with monkeypatch.context() as patch:
        patch.setattr(migrations, "MIGRATIONS",
                      [m for m in migrations.MIGRATIONS if m[0] < 5])
        old = Database(path)
    bound = NOW - timedelta(days=2)
    old.set_state("gmail_last_sync", bound.isoformat())

    db = Database(path)  # replays the missing migrations, including 6
    _application(db)
    gmail = FakeGmail()

    await run_mail_cycle(db, gmail, FakeLLM(), senders=["free-work.com"],
                         user_id=1)

    assert f"after:{int(bound.timestamp())}" in gmail.calls[0]


# --- what it costs (audit: the classification was counted, never capped) -----

async def test_an_exhausted_budget_defers_the_classification(db):
    """Over its month's budget, the account's emails wait: no model call, the
    window stays before them, and the next cycle classifies them."""
    from src import llm_usage
    job = _application(db)
    llm_usage.record(db, user_id=1, purpose="refine", input_tokens=0,
                     output_tokens=0, cost_eur=1000.0)
    llm = FakeLLM({"intent": "rejection", "confidence": "high"})

    outcome = await run_mail_cycle(db, FakeGmail([_mail()]), llm,
                                   senders=["free-work.com"], user_id=1)

    assert (llm.calls, outcome.deferred) == (0, 1)
    assert db.get_application_status(job.id, user_id=1) == "sent"
    with db._conn() as conn:
        conn.execute("DELETE FROM llm_usage")
    await _cycle(db, [_mail()], [{"intent": "rejection", "confidence": "high"}])
    assert db.get_application_status(job.id, user_id=1) == "rejected"


async def test_the_classification_is_charged_to_the_inbox_owner():
    """Without its `user_id`, every classification went to the common pot."""
    from src.mail.classify import classify

    class Recorder:
        user_id = "unset"

        async def classify_email(self, sender, subject, body, *, user_id=None):
            Recorder.user_id = user_id
            return {"intent": "other", "confidence": "high"}

    await classify(Recorder(), "rh@qonto.com", "Objet", "Corps", user_id=7)

    assert Recorder.user_id == 7
