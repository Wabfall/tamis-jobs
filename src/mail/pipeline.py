"""The email tracking cycle: read, attach, classify, decide.

The only module of the package that writes. Its principle fits in one sentence:
when in doubt, write nothing. Late tracking catches up at the next cycle; wrong
tracking is discovered too late, and only because an interview was missed.

It does not notify by itself: it returns what it did, and the caller decides
what to say about it. That is what allows testing it without starting Telegram.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from src import budget
from src.database import advances
from src.mail.classify import INTENT_STATUS, classify
from src.mail.gmail import GmailUnavailable
from src.mail.match import Candidate, Match, match_email
from src.mail.query import build_query
from src.users import user_state_key

logger = logging.getLogger(__name__)

# The incremental window, in the `state` table.
SYNC_KEY = "gmail_last_sync"
# The IMAP box's own window (`src/mail/imap.py`).
IMAP_SYNC_KEY = "imap_last_sync"

# Pages fetched at most in one cycle. At 50 emails per page, a cycle catches up
# 250 emails; beyond that it stops and the window does not move, rather than
# holding the hourly task for a whole hour. The remainder is taken up at the
# next cycle, which will redo the network requests but not the model calls.
MAX_PAGES = 5

# How far the window moves back when a cycle read nothing at all. Gmail does
# not index instantly: an email arrived one second before the query may only
# appear in it later. Setting the window to the current time would push it out
# of the next `after:` — the only loss nothing catches up. The overlap only
# costs rows already recorded.
INDEX_LAG = timedelta(minutes=15)

# What it takes to take up a skipped email: `after:` is strict, the window must
# sit just before it so that the next query brings it back.
RETRY_MARGIN = timedelta(seconds=1)


@dataclass
class MailOutcome:
    """What a cycle produced, so that the caller notifies without reading the
    database again.

    Returned in memory, and nothing keeps track of it: a crash between writing
    the status and sending to Telegram leaves the user unwarned. It is a
    choice, not an oversight — the status itself is right and stays visible on
    the board and in `/suivi`. A `notified_at` column would drag a catch-up
    protocol into every following task to save a notification, never data.
    """
    # Statuses set on their own. Each entry is a dictionary carrying
    # message_id, job_id, status, intent, title, company, subject, sender:
    # enough to write a message without going back to the database.
    applied: list[dict] = field(default_factory=list)
    # Questions to ask, exactly the same shape — it is the same dictionary, it
    # simply was not applied.
    proposed: list[dict] = field(default_factory=list)
    unmatched: int = 0
    classified: int = 0
    # Left for a later cycle: the account's LLM budget or hourly rate ran out.
    deferred: int = 0
    # Gmail refused or could not be reached: its HTTP status, 0 for the
    # network, None when all went well. 400 and 401 mean the token is dead.
    gmail_error: int | None = None


def _since(db, catchup_days: int, *, user_id: int,
           window: str = SYNC_KEY) -> datetime:
    """The window's lower edge: the last synchronisation, or the catch-up.

    An unreadable value must not prevent the cycle: it falls back to the
    catch-up window, at the cost of reading again a few emails already recorded
    — which costs nothing, idempotency sets them aside.
    """
    raw = db.get_state(user_state_key(user_id, window), "")
    if raw:
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            logger.warning(
                "%s unreadable (%r) — back to the catch-up window",
                SYNC_KEY, raw,
            )
    return datetime.now(timezone.utc) - timedelta(days=catchup_days)


def _candidates(db, *, user_id: int) -> tuple[list[Candidate], dict[str, dict]]:
    """The attachment candidates, and what to name them with in a message."""
    rows = db.get_mail_candidates(user_id=user_id)
    candidates = [
        Candidate(
            job_id=row["job_id"], company=row["company"] or "",
            title=row["title"] or "",
            status_at=(datetime.fromisoformat(row["status_at"])
                       if row["status_at"] else None),
        )
        for row in rows
    ]
    return candidates, {row["job_id"]: row for row in rows}


def _best(matches: list[Match]) -> Match:
    """The best supported attachment. It only serves to phrase the question.

    Choosing here writes nothing: when there are several candidates, the status
    only moves on confirmation. What is forbidden is deciding alone between two
    applications at the same employer — not offering the most likely one to
    someone who will know which one it is.
    """
    return max(
        matches,
        key=lambda m: (len(m.signals), m.confidence == "high", m.job_id),
    )


def _next_window(emails: list, retries: list[datetime]) -> datetime:
    """The next cycle's lower edge: how far it read, not what time it is.

    The window follows the last email really handled and not the current time:
    between the query and this line, an email may have arrived. The last email
    may be read twice — that is free, its row already exists.

    A skipped email — the model unreachable in the middle of a page — brings
    the window back just before it: that is what makes "it will be taken up at
    the next cycle" true. More recent emails will be read again, all already
    recorded, so with no extra model call.

    Nothing was read: move back by `INDEX_LAG` rather than sitting on the
    current time, for the same reason it is never set there.
    """
    window = max((email.received_at for email in emails),
                 default=datetime.now(timezone.utc) - INDEX_LAG)
    if retries:
        window = min(window, min(retries) - RETRY_MARGIN)
    return window


def _older_page(query: str, batch: list) -> str:
    """The same query, capped at the top by the oldest email already read.

    Gmail returns the most recent first: what a capped page left behind is
    older than everything in it. A `before:` in seconds since the epoch,
    stacked with the window's `after:`, therefore moves back one page per
    round.

    The second of the oldest email is kept in the next page (`+ 1`) and not
    cut: a bulk send drops several emails in the same second, and the
    truncation sometimes falls in the middle. The oldest will be read again for
    nothing — a row already recorded, no model and no write — where cutting it
    flush would lose its neighbours without a word.
    """
    oldest = min(email.received_at for email in batch)
    return f"{query} before:{int(oldest.timestamp()) + 1}"


async def run_mail_cycle(db, gmail, llm, senders: list[str],
                         catchup_days: int = 3,
                         limit: int = 50, *, user_id: int,
                         window: str = SYNC_KEY) -> MailOutcome:
    """A complete round: what Gmail has that is new, and what is done with it.

    `window` names the state key of the reading window: one per mailbox, so
    an account reading both Gmail and an IMAP box moves each on its own.
    """
    outcome = MailOutcome()
    if not getattr(gmail, "configured", False):
        return outcome

    since = _since(db, catchup_days, user_id=user_id, window=window)
    query = build_query(db, senders, since, user_id=user_id)
    if not query:
        logger.info("email tracking: nothing to search for, no query sent")
        return outcome

    # Once for the whole cycle: a page that sets statuses writes, and reading
    # the candidates again between two pages would set aside older emails in
    # the name of a `status_at` the previous page has only just set.
    #
    # The downside, better said: this snapshot also freezes the `status_at`
    # entered by hand. A status advanced from the board while the cycle runs
    # will not set aside the emails preceding it — only `advances()` is then
    # left to hold them back, and `advances()` lets `rejected` through from any
    # state. For a rejection it is defensible: it arrives at any time,
    # including after an interview.
    candidates, by_id = _candidates(db, user_id=user_id)
    emails: list = []
    retries: list[datetime] = []
    page_query = query
    truncated = False

    try:
        for _ in range(MAX_PAGES):
            batch = await gmail.fetch(page_query, limit=limit)
            for email in batch:
                try:
                    if not await _handle(db, llm, email, candidates, by_id,
                                         outcome, user_id=user_id):
                        # The model answered, but nothing usable: the same fate
                        # as an outage, the window must stay before it.
                        retries.append(email.received_at)
                except Exception:
                    # The model unreachable, an unexpected body: that email
                    # will be taken up at the next cycle. Letting the error out
                    # would take the `outcome` with it, and so the announcement
                    # of the statuses this cycle has just set — set, never
                    # told, and nothing in the database to catch up.
                    logger.exception("email tracking: email %s skipped",
                                     email.message_id)
                    retries.append(email.received_at)
            emails.extend(batch)
            truncated = bool(getattr(gmail, "truncated", False))
            if not truncated or not batch:
                break
            # Emails remain, all older than this page: move back one page
            # rather than abandoning them.
            older = _older_page(query, batch)
            if older == page_query:
                # The page no longer moves back: more than `limit` emails carry
                # the same second of receipt. Insisting would make the cycle
                # spin on the spot, every hour and forever. Stop, and
                # `truncated` stays true — the window will not move.
                logger.warning(
                    "email tracking: pagination no longer moves back (%d "
                    "emails in the same second?) — stopping at %s", len(batch), older,
                )
                break
            page_query = older
    except GmailUnavailable as e:
        # The window is not touched. Moving it forward here would silently lose
        # everything that arrived during the outage, and the symptom — tracking
        # that no longer moves — would not look like its cause. What the pages
        # already read set stays set, and is still to be notified.
        logger.warning("email tracking: Gmail unreachable (HTTP %s) — %s",
                       e.status or "network", e)
        outcome.gmail_error = e.status or 0
        return outcome

    if truncated:
        # Cap reached, some remain. The window does not move: the next cycle
        # will take the same path — network requests, but no model call, the
        # emails read being already recorded — and go one armful further. The
        # backlog shrinks; moving forward would lose it.
        logger.warning(
            "email tracking: cap of %d pages reached and emails remain — the "
            "window stays at %s, continued at the next cycle",
            MAX_PAGES, since.isoformat(),
        )
    else:
        db.set_state(user_state_key(user_id, window),
                     _next_window(emails, retries).isoformat())

    logger.info(
        "email tracking: %d emails, %d statuses set, %d questions, %d unmatched",
        len(emails), len(outcome.applied), len(outcome.proposed),
        outcome.unmatched,
    )
    return outcome


def _refused(db, user_id: int) -> bool:
    """True if this account may not pay for one more classification now."""
    from src.users import UserRepository

    user = UserRepository(db).get(user_id)
    return user is not None and budget.refusal(db, user, "mail") is not None


async def _handle(db, llm, email, candidates, by_id,
                  outcome: MailOutcome, *, user_id: int) -> bool:
    """Handles one email. False if it must be taken up at the next cycle.

    A single case returns false: the model answered, but nothing usable. Its
    row exists, without an intent — and neither `get_pending_mail_ids` (which
    wants an intent) nor `get_unmatched_emails` (which wants a null job_id)
    shows it. If the window went beyond it, nothing would bring it back.
    """
    known = db.get_email_event(email.message_id, user_id=user_id)
    if known and known["intent"]:
        # Already handled. Idempotency holds here: an email read again after a
        # restart goes through neither the model nor a write.
        return True

    def _log(job_id=None, intent=None, confidence=None, applied=False,
             decided=False):
        db.record_email_event(
            message_id=email.message_id, thread_id=email.thread_id,
            received_at=email.received_at, sender=email.sender,
            subject=email.subject, job_id=job_id, intent=intent,
            confidence=confidence, applied=applied,
            decided_at=datetime.now(timezone.utc) if decided else None,
            user_id=user_id,
        )

    matches = match_email(email.sender, email.subject, email.body,
                          email.received_at, candidates)
    if not matches:
        # Recorded with its sender, and nothing else. It is the trace that will
        # tell which domains the query is missing: a relevant email from an
        # unexpected sender is missed by construction, one must at least be
        # able to notice it afterwards.
        _log()
        outcome.unmatched += 1
        return True

    job_id = _best(matches).job_id
    if _refused(db, user_id):
        # Budget or hourly rate used up (audit: classification was counted but
        # never capped). Recorded without an intent, exactly like an
        # unreadable answer: the window stays before it and a later cycle
        # classifies it once the budget allows.
        _log(job_id=job_id)
        outcome.deferred += 1
        return False
    classification = await classify(llm, email.sender, email.subject,
                                    email.body, user_id=user_id)
    if classification is None:
        # Without an intent: the row exists for the trace, and the next cycle
        # will take it up, since `intent` is still NULL in it — provided the
        # window stays before it, which the caller ensures on this false.
        _log(job_id=job_id)
        return False

    outcome.classified += 1
    target = classification.status
    if target is None:
        _log(job_id=job_id, intent=classification.intent,
             confidence=classification.confidence, decided=True)
        return True

    row = by_id.get(job_id, {})
    entry = {
        "message_id": email.message_id, "job_id": job_id, "status": target,
        "intent": classification.intent,
        "title": row.get("title") or "", "company": row.get("company") or "",
        "subject": email.subject, "sender": email.sender,
    }

    # Three outcomes, and exactly one per email: write, ask, file. Only one of
    # the three touches an application.

    def _write():
        """The status is set, and the matter closed at the same time."""
        # Dated by the email, not by the reading: the funnel counts the
        # interview on the day it was offered, even read a day late.
        db.set_application_status(job_id, target, user_id=user_id,
                                  source="gmail", at=email.received_at)
        _log(job_id=job_id, intent=classification.intent,
             confidence=classification.confidence, applied=True, decided=True)
        outcome.applied.append(entry)

    def _ask():
        """Nothing is written, the question goes out.

        Recorded without `decided_at`, and it is this absence — not a flag —
        that makes the question asked again: `get_pending_mail_ids` selects on
        `decided_at IS NULL`. Filling it here would close the question before
        it is asked.
        """
        _log(job_id=job_id, intent=classification.intent,
             confidence=classification.confidence)
        outcome.proposed.append(entry)

    def _classify():
        """Read, filed, and nothing more to draw from it: neither write nor
        question."""
        _log(job_id=job_id, intent=classification.intent,
             confidence=classification.confidence, decided=True)

    sure = (
        len(matches) == 1
        and matches[0].confidence == "high"
        and classification.confidence == "high"
    )
    current = db.get_application_status(job_id, user_id=user_id)

    if not advances(current, target):
        # The status is already further along. Record the reading and keep
        # quiet, sure or not: "move back to acknowledgement of receipt?" is not
        # a question one asks someone, and a yes would change nothing —
        # `apply_proposal` would refuse it for the same reason.
        _classify()
    elif sure:
        _write()
    else:
        # Doubt, one way or the other, on an email that would move things
        # forward.
        _ask()
    if target == "interview" and sure:
        # One more round of the process, whether the status just moved or
        # was already "Interview": its kind guessed from the email's words.
        _note_round(db, job_id, email, user_id=user_id)
    return True


def _note_round(db, job_id: str, email, *, user_id: int) -> None:
    from src import rounds
    current = db.get_rounds(job_id, user_id=user_id)
    if current is None:         # no application: nothing to add a round to
        return
    updated = rounds.add_from_mail(current, message_id=email.message_id,
                                   text=f"{email.subject}\n{email.body[:4000]}")
    if updated is not None:
        db.set_rounds(job_id, updated, user_id=user_id)


def _received(value) -> datetime | None:
    """The stored reception date, or None (then: now) if unreadable."""
    try:
        moment = datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None
    if moment is not None and moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def apply_proposal(db, message_id: str, *, user_id: int) -> tuple[str, str] | None:
    """Sets the status an email announces, after confirmation. (job_id,
    status).

    Here rather than in the bot: the cycle and the button must set exactly the
    same thing, and the monotony rule must not exist in two copies.

    Returns None if the event is unknown, without a usable intent, already
    settled, if the offer has disappeared, or if the status has moved forward
    since — between the question and the answer, the user may have moved the
    application themselves.
    """
    event = db.get_email_event(message_id, user_id=user_id)
    if event is None or not event["job_id"]:
        return None

    if event["decided_at"]:
        # Already settled. A Telegram keyboard stays tappable forever: without
        # this line, Monday's "no" turns into Thursday's "yes", with a press on
        # an old button scrolled up in the thread, and the rejection gets
        # written on a live application against an explicit no.
        logger.info("email %s already settled — confirmation ignored", message_id)
        return None

    target = INTENT_STATUS.get(event["intent"] or "")
    if target is None:
        return None

    if db.get_by_id(event["job_id"]) is None:
        # The offer disappeared between the question and the answer. Setting
        # the status would create an application row no view shows —
        # `get_pipeline` joins on `jobs` — and the user would be confirmed a
        # tracking they will find nowhere.
        logger.warning("email %s: offer %s gone — nothing set",
                       message_id, event["job_id"])
        return None

    if not advances(db.get_application_status(event["job_id"], user_id=user_id),
                   target):
        db.mark_email_decided(message_id, applied=False, user_id=user_id)
        return None

    db.set_application_status(event["job_id"], target, user_id=user_id,
                              source="gmail",
                              at=_received(event.get("received_at")))
    db.mark_email_decided(message_id, applied=True, user_id=user_id)
    return event["job_id"], target


def dismiss_proposal(db, message_id: str, *, user_id: int) -> bool:
    """Closes a proposal without setting anything. False if nothing was open.

    The same guard as its counterpart `apply_proposal`, and for the same
    reason: a Telegram keyboard stays tappable forever. One confirms, the
    status is set, then one changes one's mind and taps "Ignore" on the same
    message. Nothing is undone — `applied` never moves back — and without this
    false, the caller would announce a dismissal the database contradicts.
    """
    event = db.get_email_event(message_id, user_id=user_id)
    if event is None or event["decided_at"]:
        return False
    db.mark_email_decided(message_id, applied=False, user_id=user_id)
    return True
