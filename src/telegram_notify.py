"""Telegram per user: flag, personal sends, operations.

This module only talks to Telegram through a notifier whose every send takes
the chat as first argument, and the reader's language as `language`. It
knows neither the bot nor main.py: main calls it. The pause is batch 1's
(src/pause.py), re-exported here so that the send loops and their tests only
know one.
"""
import copy
import logging
from datetime import datetime, timedelta, timezone

from telegram.error import Forbidden

from src import budget, thresholds
from src.i18n import gettext, localise, user_language
from src.notifier import UserChannel
from src.pause import is_paused
from src.preferences import company_followed
from src.user_prefs import load as load_prefs, saved_at, to_scoring
from src.users import OWNER_USER_ID

logger = logging.getLogger(__name__)


def multi_user_enabled(search) -> bool:
    """True when per-user scores are authoritative (batch 4's flag).

    getattr rather than direct access: tests build the bot and the digest
    with SimpleNamespaces carrying only what they test, and a missing
    `search` means "historical path".
    """
    return bool(getattr(search, "multi_user_scoring", False))


_AXES = {"growth": "score_growth", "stack": "score_stack",
         "passion": "score_passion", "money": "score_money",
         "housing": "score_housing"}


def personalise(job, row: dict):
    """A copy of the offer carrying this user's score and axes.

    The Telegram rendering reads `job.score` and the axes: rather than
    teaching the notifier a second source, it is handed the offer as this
    user sees it. A copy and not a mutation: the same instance may serve two
    users in the same loop.

    Shape of the dict set by the contract's amendment (point 11): `score`,
    `prescore`, already decoded `axes`, `refined`. A missing axis (offer not
    refined yet) leaves the offer's shared value.
    """
    personal = copy.copy(job)
    personal.score = row["score"]
    for key, attr in _AXES.items():
        if key in row["axes"]:
            setattr(personal, attr, row["axes"][key])
    return personal


def personal_scores(db, user_id: int, job_ids: list[str]) -> dict[str, int]:
    """{job_id: score} of this user, for the offers they do not exclude.

    Read directly from `user_job_scores`: UserScores (batch 4) only exposes
    ranked lists, and /search as well as /suivi start from offers already
    chosen. An offer excluded by its hard filter, or not rated yet, is
    missing from the result.
    """
    if not job_ids:
        return {}
    marks = ",".join("?" * len(job_ids))
    with db._conn() as conn:
        rows = conn.execute(
            f"""SELECT job_id, score FROM user_job_scores
                WHERE user_id = ? AND job_id IN ({marks})
                  AND excluded IS NULL AND score IS NOT NULL""",
            (user_id, *job_ids),
        ).fetchall()
    return {row["job_id"]: row["score"] for row in rows}


def _prefs_reader(db, prefs_for):
    """A user's expectations, translated as scoring reads them."""
    return prefs_for or (lambda user_id: to_scoring(load_prefs(db, user_id)))


def linked_users(users) -> list:
    return [user for user in users.list_active() if user.telegram_chat_id]


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _log_failure(user, what: str, exc: Exception) -> None:
    """Log, never unlink: a block is lifted in one gesture on Telegram's
    side, and an account unlinked automatically would have to go through the
    whole process again."""
    if isinstance(exc, Forbidden):
        logger.warning(
            "%s not sent to user %s: they blocked the bot. Account left "
            "linked, unblocking is enough to resume everything.", what, user.id)
    else:
        logger.error("%s not sent to user %s", what, user.id, exc_info=exc)


# An alert says "new, and for you". Twenty-four hours cover the 6-hour cycle
# and the delay of a refinement held back by the budget. Beyond that, the
# offer goes to the digest, which draws five offers a day from the stock.
ALERT_MAX_AGE = timedelta(hours=24)


async def send_personal_alerts(db, notifier, users, scores, *,
                               prefs_for=None,
                               now: datetime | None = None) -> dict[int, int]:
    """The cycle's alerts, to each according to their threshold. Returns
    {user_id: sent}.

    A failing user — bot blocked, chat deleted, network — does not break the
    loop: the next ones get theirs.
    """
    read_prefs = _prefs_reader(db, prefs_for)
    horizon = (now or datetime.now(timezone.utc)) - ALERT_MAX_AGE
    sent: dict[int, int] = {}
    for user in linked_users(users):
        if is_paused(db, user.id):
            continue
        applied = thresholds.effective(db, user.id, read_prefs(user.id))
        fresh = [(job, row) for job, row
                 in scores.pending_alerts(user.id, applied.alert)
                 if _utc(job.first_seen) >= horizon]
        # A followed company's new offer is news whatever its score.
        watched = load_prefs(db, user.id).companies_watch
        if watched:
            seen = {job.id for job, _ in fresh}
            fresh += [(job, row) for job, row in scores.pending_alerts(user.id, 0)
                      if job.id not in seen and _utc(job.first_seen) >= horizon
                      and company_followed(job, watched)]
        # A rank always lets something through: capped per day, so that a
        # busy cycle does not turn the alert into a second digest.
        left = thresholds.alerts_left(db, user.id, applied.mode)
        if left is not None:
            fresh = fresh[:left]
        gone: list[str] = []
        try:
            for job, row in fresh:
                await notifier.send_alert(user.telegram_chat_id,
                                          personalise(job, row),
                                          language=user_language(user))
                gone.append(job.id)
        except Exception as exc:
            _log_failure(user, "alert", exc)
        # Only what really went out is marked: the rest will try again at
        # the next cycle, or go to the digest.
        if gone:
            scores.mark_notified(user.id, gone)
            if left is not None:
                thresholds.count_alerts(db, user.id, len(gone))
        sent[user.id] = len(gone)
    return sent


async def send_personal_digests(db, notifier, users, scores, *,
                                prefs_for=None) -> dict[int, int]:
    """The 8 a.m. digest, everyone their own. Returns {user_id: offers shown}.

    The digest's stock is `pending_alerts` at the digest threshold: not
    notified yet, above the threshold, best first. That is exactly the
    semantics of the old `get_digest_candidates` — an alerted offer is
    notified, so never offered again, and the remainder waits for the next
    day.
    """
    read_prefs = _prefs_reader(db, prefs_for)
    shown_count: dict[int, int] = {}
    for user in linked_users(users):
        if is_paused(db, user.id):
            continue
        # An account that never saved its preferences is not served: it has no
        # score, and "nothing above the threshold" every morning would tell it
        # the tool looked for it. (Alerts need no such test: no score, no alert.)
        if saved_at(db, user.id) is None:
            continue
        sp = read_prefs(user.id)
        chat = user.telegram_chat_id
        language = user_language(user)
        threshold = thresholds.effective(db, user.id, sp).digest
        candidates = [personalise(job, row) for job, row
                      in scores.pending_alerts(user.id, threshold)]
        try:
            shown = await notifier.send_digest(chat, candidates,
                                               limit=sp.digest_size,
                                               language=language)
        except Exception as exc:
            # Nothing is marked: the digest will come back whole tomorrow,
            # like the historical path which only marks after a complete
            # send.
            _log_failure(user, "digest", exc)
            continue
        if shown:
            scores.mark_notified(user.id, [job.id for job in shown])
        shown_count[user.id] = len(shown)
        try:
            await notifier.send_mail_recap(
                chat, db.get_email_events_decided_since(hours=24,
                                                        user_id=user.id),
                language=language)
        except Exception as exc:
            _log_failure(user, "mail recap", exc)
    return shown_count


def owner_channel(notifier, users) -> UserChannel:
    """Account no. 1 seen as a conversation, read again on every call: it may
    have been linked again between two digests."""
    owner = users.get(OWNER_USER_ID)
    return UserChannel(notifier, owner.telegram_chat_id if owner else None,
                       user_language(owner) if owner else None)


async def run_digest(db, notifier, users, scores, search, *, legacy_digest,
                     prefs_for=None) -> None:
    """The 8 a.m. digest, by the path the flag designates.

    `legacy_digest` is `main.send_daily_digest`, injected so as not to import
    main from here. On the historical path, it serves account no. 1 alone,
    with its own pause.
    """
    if multi_user_enabled(search):
        await send_personal_digests(db, notifier, users, scores,
                                    prefs_for=prefs_for)
        return
    channel = owner_channel(notifier, users)
    if channel.chat_id is None:
        logger.warning("digest not sent: account no. 1 has not linked Telegram")
        return
    await legacy_digest(db, channel, search,
                        paused=is_paused(db, OWNER_USER_ID))


def admin_recipients(db, users) -> list:
    """The active admins, linked, and not paused."""
    return [user for user in linked_users(users)
            if user.is_admin and not is_paused(db, user.id)]


class CycleChannel:
    """What the collection cycle and the weekly report send.

    `run_collect_cycle` and `send_health_report` talk to a notifier with the
    old signatures; this facade keeps them intact, which leaves
    `run_collect_cycle` to batch 4 without conflict.

    - Operations messages go to each active, linked, unpaused admin, in
      their language. An admin who blocked the bot does not prevent the
      others from being warned, and nothing goes up to the cycle.
    - The alert during the cycle is the historical path: it only goes to
      account no. 1. When scores are personal, it is silent —
      `run_collect_cycle` then marks `jobs.alerted`, a flag nothing reads
      any more on that path.
    """

    def __init__(self, notifier, db, users, *, multi_user: bool):
        self._notifier = notifier
        self._db = db
        self._users = users
        self._multi_user = multi_user

    async def send_alert(self, job):
        if self._multi_user:
            return
        await owner_channel(self._notifier, self._users).send_alert(job)

    async def send_source_event(self, event: str, name: str, error: str = "",
                                alternatives: list | None = None):
        await self._to_admins(
            "source event",
            lambda chat, language: self._notifier.send_source_event(
                chat, event, name, error, alternatives, language=language))

    async def send_health(self, stats):
        await self._to_admins(
            "health report",
            lambda chat, language: self._notifier.send_health(
                chat, stats, language=language))

    async def send_budget_notices(self) -> None:
        """The cycle's budget warnings: 80 % and 100 % to each account
        concerned (once per threshold and per month), the global cap to the
        admins. A paused account or one without Telegram gets nothing here:
        the pages' banner warns it anyway."""
        for user, text in budget.pending_notices(self._db, self._users.list_active()):
            if not user.telegram_chat_id or is_paused(self._db, user.id):
                continue
            try:
                await self._notifier.send_text(user.telegram_chat_id, text)
            except Exception as exc:
                _log_failure(user, "budget warning", exc)
        text = budget.global_notice(self._db)
        if text:
            await self._to_admins(
                "global cap", lambda chat, language: self._notifier.send_text(
                    chat, localise(language, text)))

    async def _to_admins(self, what: str, send) -> None:
        for admin in admin_recipients(self._db, self._users):
            try:
                await send(admin.telegram_chat_id, user_language(admin))
            except Exception as exc:
                _log_failure(admin, what, exc)


async def send_goal_reminders(db, notifier, users, *, today=None) -> list[int]:
    """Friday's reminder, to those whose weekly goal is not met yet.

    Only a reminder, and only once a week: the goal is the user's own, the
    bot does not nag. Returns the accounts told. The count is the Pro
    `funnel` service's: without it, no reminder.
    """
    from src import extensions
    funnel = extensions.current().service("funnel")
    told: list[int] = []
    if funnel is None:
        return told
    for user in linked_users(users):
        if is_paused(db, user.id):
            continue
        goal = load_prefs(db, user.id).weekly_goal
        if not goal:
            continue
        sent = funnel.this_week_sent(db, user.id, today=today)
        if sent >= goal:
            continue
        try:
            await notifier.send_text(user.telegram_chat_id, gettext(
                user_language(user),
                "🎯 {sent} application(s) sent this week, for a goal of "
                "{goal}. Your workbench lists what is ready to go.",
                sent=sent, goal=goal))
            told.append(user.id)
        except Exception as exc:
            _log_failure(user, "goal reminder", exc)
    return told



def weekly_recap(db, user, *, now=None) -> dict:
    """The week of one account, for Sunday's message: nuggets that arrived,
    applications sent, replies received, interviews and reminders ahead."""
    from datetime import datetime, timedelta, timezone

    from src import reminders, thresholds, user_prefs
    from src.personal_scoring import UserScores

    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=7)).isoformat()
    prefs = load_prefs(db, user.id)
    alert = thresholds.effective(db, user.id, user_prefs.to_scoring(prefs), now=now).alert
    nuggets = 0
    for job, _verdict, _status in UserScores(db).board(user.id):
        first = job.first_seen.isoformat() if job.first_seen else ""
        if first >= since and job.score is not None and job.score >= alert:
            nuggets += 1
    with db._conn() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) FROM application_events WHERE user_id = ? AND at >= ? GROUP BY status",
            (user.id, since)).fetchall()
    moves = {row[0]: row[1] for row in rows}
    replies = sum(moves.get(s, 0) for s in ("acknowledged", "interview", "answered", "offer", "rejected"))
    ahead = db.get_interviews(user_id=user.id, since=now.isoformat())
    # Reminders falling due within the next three days.
    due = [r for r in reminders.reminders(db, user.id, (now + timedelta(days=3)).date()).values()
           if r.get("late")]
    return {"nuggets": nuggets, "sent": moves.get("sent", 0), "replies": replies,
            "interviews": len(ahead), "reminders": len(due)}


async def send_weekly_recaps(db, notifier, users, *, now=None) -> list[int]:
    """Sunday's recap, to the accounts that asked for it (`weekly_recap`)."""
    told: list[int] = []
    for user in linked_users(users):
        if is_paused(db, user.id) or not load_prefs(db, user.id).weekly_recap:
            continue
        week = weekly_recap(db, user, now=now)
        try:
            await notifier.send_text(user.telegram_chat_id, gettext(
                user_language(user),
                "🗓 Your week: {nuggets} nugget(s), {sent} application(s) sent, "
                "{replies} reply(ies). Ahead: {interviews} interview(s), "
                "{reminders} reminder(s) to send. The board has the detail.",
                **week))
            told.append(user.id)
        except Exception as exc:
            _log_failure(user, "weekly recap", exc)
    return told
