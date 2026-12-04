import html as _html
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          MessageHandler, filters)

from src.auth.tokens import OneTimeTokens
from src.calibration import MIN_SAMPLES, expected_currency, measure_bias_by_market
from src import applications, manual_offer
from src.database import Database, advances
from src.i18n import (LANGUAGE_NAMES, LANGUAGES, gettext, ngettext,
                      normalise, user_language)
from src.mail.classify import INTENT_STATUS
from src.mail.pipeline import apply_proposal, dismiss_proposal
from src.notifier import (STATUS_LABELS as _STATUS_LABELS, UserChannel,
                          board_link, format_mail_proposal, job_keyboard,
                          mail_keyboard,
                          split_for_telegram, status_label)
from src.pause import is_paused, set_paused
from src import personal_scoring, search_plan, user_prefs
from src.personal_scoring import UserScores
from src.scorer import rescore
from src.telegram_link import LinkOutcome, redeem_link
from src.telegram_notify import (multi_user_enabled, personal_scores,
                                 personalise)
from src.user_prefs import load as load_prefs, to_scoring
from src.users import OWNER_USER_ID, User, UserRepository

logger = logging.getLogger(__name__)


# Prefixes of the rejection reasons produced by a config.yml rule, hence
# revocable. `stale` is one of them: max_age_days can be raised.
_RULE_PREFIXES = frozenset({
    "title", "seniority", "country", "region", "company", "language", "stale",
    # The pre-LLM gate of the multi-user path (batch 5 of open
    # expectations): the cycle forgets its refusals by itself at the first run
    # after a preferences save or an account switched on or off;
    # `/reconsider gate` stays for a change of taxonomy.
    "gate",
})


def _plan_lines(stats: dict[str, dict], language: str | None = None) -> list[str]:
    """The search plan in /market: per source, what its queries fetched and
    got through the gate, then the most barren ones — those that fetch
    without keeping anything, a signal to touch up the taxonomy."""
    if not stats:
        return []
    per_source: dict[str, list[int]] = {}
    for row in stats.values():
        totals = per_source.setdefault(row["source"], [0, 0, 0])
        totals[0] += 1
        totals[1] += row["fetched"]
        totals[2] += row["passed"]
    lines = ["\n" + gettext(language, "<b>Search plan:</b>")]
    lines += ["  " + gettext(
        language, "{source}: {n} query(ies), {fetched} fetched, {passed} "
                  "through the gate",
        source=_e(source), n=n, fetched=fetched, passed=passed)
        for source, (n, fetched, passed) in sorted(per_source.items())]
    barren = sorted((row for row in stats.values()
                     if row["fetched"] and not row["passed"]),
                    key=lambda row: -row["fetched"])[:5]
    if barren:
        lines.append("  " + gettext(language,
                                    "<i>Fetch without keeping anything:</i>")
                     + " " + ", ".join(
            f"{_e(row['term'])} @ {_e(row['place'])} ({row['fetched']})"
            for row in barren))
    return lines


# Beyond this, an application without a reply deserves a follow-up. Ten
# working days, i.e. two weeks: enough for the recruiter to have gone
# through their pile, not enough for the job to be filled.
_FOLLOW_UP_DAYS = 14

# How many unmatched senders /suivi names, and over what depth. The window
# matters as much as the cap: this list serves to correct `mail.senders`, and
# an orphan from six months ago calls for a correction probably made long
# ago.
_ORPHANS_SHOWN = 10
_ORPHANS_DAYS = 7

_ADMIN_ONLY = "🔒 Command reserved for administrators."

# What /start <token> answers. Always an answer, even to a stranger: they
# just followed a link, and silence would not tell them whether to generate
# a new one. None names another account than their own.
_LINK_REPLIES = {
    LinkOutcome.LINKED: "✅ Telegram linked to the account <b>{name}</b>. "
                        "Alerts and digest will arrive here. /top to start.",
    LinkOutcome.ALREADY: "This Telegram is already linked to the account "
                         "<b>{name}</b>.",
    LinkOutcome.TAKEN: "⛔ This Telegram is already linked to another "
                       "account. Unlink it from that account's Preferences "
                       "page, then generate a new link.",
    LinkOutcome.INVALID: "⛔ Link expired or already used. Generate a new "
                         "one from the Preferences page: it is valid for 15 "
                         "minutes.",
    LinkOutcome.INACTIVE: "⛔ This account is deactivated or no longer exists.",
}


# The first web address in a message: what the share sheet of a phone sends,
# often after the page's title.
_URL = re.compile(r"https?://[^\s<>\"']+")

# The refusals of `manual_offer`, by stable code: the board says the same.
_MANUAL_REFUSALS = {
    "url": "Paste a web address starting with http:// or https://.",
    "private": "This address does not lead to a public site.",
    "dns": "This site cannot be found.",
}


def _e(text) -> str:
    """Escape for Telegram HTML element content, like the notifier does."""
    return _html.escape(str(text or ""), quote=False)


def _attr(text) -> str:
    """Escape for an HTML attribute (a link's href), quotes included."""
    return _html.escape(str(text or ""), quote=True)


def _pending_proposal(row: dict) -> dict:
    """The `email_events` row put back into the shape of a proposal.

    `format_mail_proposal` names the status a yes would set, and that status
    does not live in the database: the intent is what is recorded. The same
    `INTENT_STATUS` as the cycle translates it back, so that the question
    asked again is literally the one that was asked.
    """
    return {
        **row,
        "status": INTENT_STATUS.get(row["intent"]) or row["intent"],
        "title": row.get("title") or "",
        "company": row.get("company") or "",
    }


def _domain(sender: str) -> str | None:
    """The domain of a `From` header, or None when there is none.

    A `From` is not an address: it is at best `Name <address>`, at worst a
    `Mail Delivery System <MAILER-DAEMON>` or an internal relay without an
    at sign. Naively cutting on the last at sign then returns the whole
    string, and a display name ends up in a list that promises domains —
    where it teaches nothing and blurs the real ones.
    """
    address = sender.strip().rstrip(">")
    if "<" in address:
        address = address.rsplit("<", 1)[-1]
    if "@" not in address:
        return None
    return address.rsplit("@", 1)[-1].strip().lower() or None


def _int_arg(context, default: int) -> int:
    """First command argument as a positive integer, or the default."""
    args = getattr(context, "args", None) or []
    try:
        value = int(args[0])
    except (IndexError, TypeError, ValueError):
        return default
    return value if value > 0 else default


def _telegram_language(update) -> str | None:
    """The language Telegram reports for the sender, if supported."""
    sender = getattr(update, "effective_user", None)
    return normalise(getattr(sender, "language_code", None))


class JobBot:
    """Receives Telegram input: inline buttons and slash commands.

    Every reply speaks the account's language (`users.language`), French by
    default.
    """

    def __init__(self, db: Database, notifier, llm, users: UserRepository,
                 letters_dir: str = "data/letters", digest_size: int = 5,
                 finance=None, search=None, companies=None,
                 employer_tiers=None, *, tokens=None, prefs_for=None,
                 user_scores=None):
        self._db = db
        self._notifier = notifier
        self._llm = llm
        # No single chat_id any more: each update is tied to the active
        # account carrying its chat, or ignored.
        self._users = users
        self._letters_dir = Path(letters_dir)
        self._digest_size = digest_size
        self._finance = finance
        self._search = search
        self._top_size = getattr(search, "top_size", 15) if search else 15
        self._companies = companies or []
        self._employer_tiers = employer_tiers
        self._tokens = tokens if tokens is not None else OneTimeTokens(db)
        # Injectable for tests; in production, the expectations saved on
        # /preferences, translated as scoring reads them.
        self._prefs_for = prefs_for or (
            lambda user_id: to_scoring(load_prefs(db, user_id)))
        self._scores = user_scores if user_scores is not None else UserScores(db)

    def set_notifier(self, notifier) -> None:
        """The notifier needs the Application's Bot, which exists only after
        the handlers are wired — so it is injected in a second step."""
        self._notifier = notifier

    # --- user ----------------------------------------------------------------

    @staticmethod
    def _chat_of(update) -> str:
        chat = getattr(update, "effective_chat", None)
        return str(getattr(chat, "id", "")) if chat else ""

    def _user_of(self, update) -> User | None:
        """The active account linked to this chat, or None — and then the
        update is ignored.

        Replaces the comparison with a single chat_id. `get_by_chat_id` only
        returns active accounts: deactivating someone cuts their Telegram in
        the same gesture, without unlinking it.
        """
        chat_id = self._chat_of(update)
        user = self._users.get_by_chat_id(chat_id) if chat_id else None
        if user is None:
            logger.warning("ignoring update from unlinked chat %r", chat_id)
        return user

    def _out(self, user: User) -> UserChannel:
        """Replies go back to the account's chat, never to another, in the
        account's language."""
        return UserChannel(self._notifier, user.telegram_chat_id,
                           user_language(user))

    async def _admin_of(self, update) -> User | None:
        """The account, if admin. A member gets a refusal, a stranger
        nothing.

        These commands rewrite the shared stock (/rescore, /recheck,
        /reconsider) or judge the list of boards in config.yml (/market).
        /skills is one of them because `missing_skills` is computed against
        profile.yaml, the profile of account no. 1: to anyone else, it would
        lie.
        """
        user = self._user_of(update)
        if user is None:
            return None
        if not user.is_admin:
            await self._out(user).send_text(
                gettext(user_language(user), _ADMIN_ONLY))
            return None
        return user

    @property
    def _multi_user(self) -> bool:
        return multi_user_enabled(self._search)

    def _shown_scores(self, user: User, jobs) -> dict:
        """The score to show per offer: theirs when scores are personal, the
        shared score on the historical path."""
        if not self._multi_user:
            return {job.id: job.score for job in jobs}
        return personal_scores(self._db, user.id, [job.id for job in jobs])

    # --- callbacks -----------------------------------------------------------

    async def on_callback(self, update, context):
        query = update.callback_query
        if query is None:
            return
        user = self._user_of(update)
        if user is None:
            await query.answer(gettext(_telegram_language(update),
                                       "Not authorised"))
            return
        lang = user_language(user)

        data = query.data or ""
        if ":" not in data:
            await query.answer()
            return

        action, job_id = data.split(":", 1)

        if action in ("up", "down"):
            self._db.record_feedback(job_id, action, user_id=user.id)
            # The thumb has no scale: on Telegram 👍 still means "I want
            # it", so it fills the Workbench as before; 👎 takes it out.
            self._db.set_shortlisted(job_id, action == "up", user_id=user.id)
            await query.answer(gettext(lang, "👍 noted") if action == "up"
                               else gettext(lang, "👎 noted"))
            return

        if action == "sent":
            # An alert's keyboard stays tappable for weeks: meanwhile an
            # email may have moved the application forward. "Applied" never
            # moves it back, and the answer says where it stands.
            current = self._db.get_application_status(job_id, user_id=user.id)
            if not advances(current, "sent"):
                await query.answer(gettext(
                    lang, "Nothing changed, already: {status}",
                    status=status_label(current, lang)))
                return

        if action in ("sent", "rejected"):
            self._db.set_application_status(job_id, action, user_id=user.id,
                                            source="telegram")
            await query.answer(
                gettext(lang, "✅ marked as sent") if action == "sent"
                else gettext(lang, "🚫 marked as rejected")
            )
            return

        if action in ("mailok", "mailno"):
            # `job_id` carries the Gmail id here. The `user_id` prevents an
            # account from settling the question asked to another.
            if action == "mailno":
                if dismiss_proposal(self._db, job_id, user_id=user.id):
                    await query.answer(gettext(lang, "✖️ ignored"))
                else:
                    await query.answer(gettext(
                        lang, "This question is no longer open"))
                return
            posed = apply_proposal(self._db, job_id, user_id=user.id)
            if posed is None:
                await query.answer(gettext(
                    lang, "Nothing set. /tracking says where the application "
                          "stands."))
                return
            await query.answer(f"✅ {status_label(posed[1], lang)}")
            return

        if action == "apply":
            await self._handle_apply(query, job_id, user)
            return

        await query.answer()

    async def _handle_apply(self, query, job_id: str, user: User):
        lang = user_language(user)
        job = self._db.get_by_id(job_id)
        if job is None:
            await query.answer(gettext(lang, "Offer not found"))
            return

        pack = applications.pack()
        if pack is None:
            await query.answer(gettext(
                lang, "File generation is not available on this server."),
                show_alert=True)
            return
        try:
            profile = pack.check(self._db, user, self._prefs_for)
        except applications.DossierRefused as refused:
            if refused.code == applications.NO_PROFILE:
                await query.answer(gettext(
                    lang, "Free profile empty: fill it in on /preferences"))
            elif refused.code == applications.BUDGET:
                await query.answer(gettext(
                    lang, "This month's LLM budget is used up: no new file "
                          "until the 1st."), show_alert=True)
            else:
                await query.answer(gettext(
                    lang, "Too many files in the last hour: try again later."),
                    show_alert=True)
            return

        out = self._out(user)
        await query.answer(gettext(lang, "Preparing the file…"))
        try:
            markdown, path = await pack.generate(
                self._db, self._llm, user, job, letters_dir=self._letters_dir,
                language=lang, source="telegram", profile=profile)
        except Exception as e:
            logger.error("application generation failed for %s: %s", job_id, e)
            await out.send_text(gettext(lang, "⚠️ Generation failed: {error}",
                                        error=e))
            return

        await out.send_document(
            markdown.encode("utf-8"),
            path.name,
            gettext(lang, "📄 File for {title} at {company}",
                    title=job.title, company=job.company),
        )

    # --- commands ------------------------------------------------------------

    async def cmd_start(self, update, context):
        """/start, and /start <token>: the only command a stranger can send.

        Without a token, an unknown chat is ignored as everywhere else. With a
        token, it is the linking opened from /preferences. An account that
        has not chosen a language yet adopts the one Telegram reports.
        """
        args = getattr(context, "args", None) or []
        if not args:
            user = self._user_of(update)
            if user is None:
                return
            await self._out(user).send_text(gettext(
                user_language(user),
                "👋 Account linked: <b>{name}</b>. /top for the best offers, "
                "/tracking for your applications.",
                name=_e(user.display_name)))
            return

        chat_id = self._chat_of(update)
        outcome, user = redeem_link(self._users, self._tokens, str(args[0]),
                                    chat_id)
        logger.info("Telegram linking from chat %s: %s", chat_id,
                    outcome.value)
        spoken = _telegram_language(update)
        if user is not None and outcome is LinkOutcome.LINKED \
                and user.language is None and spoken:
            self._users.set_language(user.id, spoken)
            user = self._users.get(user.id) or user
        lang = (user_language(user) if user is not None and user.language
                else spoken)
        name = _e(user.display_name) if user else ""
        await self._notifier.send_text(
            chat_id, gettext(lang, _LINK_REPLIES[outcome], name=name))

    async def cmd_language(self, update, context):
        """/language [fr|en]: shows or changes the account's language, the
        same one as the web pages'."""
        user = self._user_of(update)
        if user is None:
            return
        args = getattr(context, "args", None) or []
        choice = normalise(args[0]) if args else None
        if args and choice is None:
            await self._out(user).send_text(gettext(
                user_language(user), "Usage: /language [{codes}]",
                codes=" | ".join(LANGUAGES)))
            return
        if choice:
            self._users.set_language(user.id, choice)
            user = self._users.get(user.id) or user
        lang = user_language(user)
        await self._out(user).send_text(gettext(
            lang, "🌐 Language: {name}. /language {codes} to change it.",
            name=LANGUAGE_NAMES[lang], codes="|".join(LANGUAGES)))

    async def cmd_top(self, update, context):
        """The stock, one offer per message, with its buttons.

        It used to be a compact list capped at `digest_size` — five lines,
        no buttons. To launch "📄 Prepare" on an offer seen there, one had to
        find the original message in the history. That is exactly the effort
        this tool exists to remove.
        """
        user = self._user_of(update)
        if user is None:
            return
        lang = user_language(user)
        out = self._out(user)
        limit = min(_int_arg(context, default=self._top_size), 25)
        if self._multi_user:
            jobs = [personalise(job, row)
                    for job, row in self._scores.top(user.id, limit=limit)]
        else:
            jobs = self._db.get_top(limit=limit)
        if not jobs:
            await out.send_text(gettext(lang, "No scored offer yet."))
            return

        await out.send_text(ngettext(
            lang, len(jobs), "🏆 <b>Top {n} offer</b> — still open",
            "🏆 <b>Top {n} offers</b> — still open"))
        for rank, job in enumerate(jobs, start=1):
            await out.send_text(
                out.format_job(job, gettext(
                    lang, "{rank}/{total} · Score: {score}/100",
                    rank=rank, total=len(jobs), score=job.score)),
                reply_markup=job_keyboard(job, lang),
            )

    async def cmd_tracking(self, update, context):
        """Where each application stands, and for how long (/tracking).

        The missing link: the tool found offers and drafted letters, then
        nothing. Nothing said which one had been sent, nor since when it had
        been waiting for a reply — so nothing triggered a follow-up, which is
        nonetheless the cheapest action of the whole chain.
        """
        user = self._user_of(update)
        if user is None:
            return
        lang = user_language(user)
        out = self._out(user)
        pipeline = self._db.get_pipeline(user_id=user.id)
        if not pipeline:
            await out.send_text(gettext(
                lang, "No application under way. The 📄 button prepares one, "
                      "✅ marks it as sent."))
            return

        shown = self._shown_scores(user, [job for job, _, _ in pipeline])
        now = datetime.now(timezone.utc)
        groups: dict[str, list[str]] = {}
        for job, status, moment in pipeline:
            age = (" · " + gettext(lang, "{n} d", n=(now - moment).days)
                   if moment else "")
            groups.setdefault(status, []).append(
                f"  <b>{shown.get(job.id) or '?'}</b> — {_e(job.title)} @ "
                f"{_e(job.company)}{age}\n"
                f'      <a href="{_attr(job.url)}">' + gettext(lang, "→ see") + "</a>"
            )

        lines = [gettext(lang, "📌 <b>Application tracking</b>")]
        for status in Database.APPLICATION_STATUSES:
            entries = groups.get(status)
            if not entries:
                continue
            lines.append(f"\n<b>{gettext(lang, _STATUS_LABELS[status])} "
                         f"({len(entries)})</b>")
            lines += entries

        follow_ups = [
            job for job, status, moment in pipeline
            if status == "sent" and moment
            and (now - moment).days >= _FOLLOW_UP_DAYS
        ]
        if follow_ups:
            lines.append("\n<i>" + ngettext(
                lang, len(follow_ups),
                "⏰ {n} application without a reply for more than {days} "
                "days — time to follow up.",
                "⏰ {n} applications without a reply for more than {days} "
                "days — time to follow up.",
                days=_FOLLOW_UP_DAYS) + "</i>")

        orphans = self._db.get_unmatched_emails(
            limit=_ORPHANS_SHOWN + 1, days=_ORPHANS_DAYS, user_id=user.id)
        if orphans:
            overflow = len(orphans) > _ORPHANS_SHOWN
            listed = orphans[:_ORPHANS_SHOWN]
            domains = sorted({
                domain for domain in
                (_domain(mail["sender"] or "") for mail in listed)
                if domain
            })
            how_many = (gettext(lang, "More than {n}", n=_ORPHANS_SHOWN)
                        if overflow else str(len(listed)))
            detail = (f" — {_e(', '.join(domains))}" if domains else "")
            lines.append("\n<i>" + gettext(
                lang,
                "📭 {count} unmatched email(s) over {days} days{detail}. If "
                "one of these domains matters, add it to "
                "<code>mail.senders</code> in config.yml.",
                count=how_many, days=_ORPHANS_DAYS, detail=detail) + "</i>")

        for chunk in split_for_telegram("\n".join(lines)):
            await out.send_text(chunk)

        for row in self._db.get_pending_mail_proposals(user_id=user.id):
            await out.send_text(
                format_mail_proposal(_pending_proposal(row), lang),
                reply_markup=mail_keyboard(row["message_id"], lang),
            )

    async def cmd_search(self, update, context):
        user = self._user_of(update)
        if user is None:
            return
        lang = user_language(user)
        out = self._out(user)
        term = " ".join(getattr(context, "args", []) or []).strip()
        if not term:
            await out.send_text(gettext(lang, "Usage: /search <word>"))
            return

        jobs = self._db.search(term)
        if not jobs:
            await out.send_text(gettext(lang, "No result for “{term}”.",
                                        term=_e(term)))
            return
        shown = self._shown_scores(user, jobs)
        # Everything escaped, as in /tracking: a title with "<" or "&" made
        # Telegram refuse the whole message.
        lines = ["🔎 <b>" + gettext(lang, "{n} result(s) for “{term}”",
                                    n=len(jobs), term=_e(term)) + "</b>\n"] + [
            f"<b>{shown.get(j.id) or '?'}/100</b> — {_e(j.title)} @ "
            f"{_e(j.company)}\n"
            f'    <a href="{_attr(j.url)}">' + gettext(lang, "→ see") + "</a>"
            for j in jobs
        ]
        await out.send_text("\n".join(lines))

    # --- an offer added by hand ------------------------------------------------

    async def cmd_add(self, update, context):
        """/add <url>: the same as sending the address alone."""
        await self._add_from_text(update, " ".join(getattr(context, "args", []) or []),
                                  usage=True)

    async def on_text(self, update, context):
        """A plain message: an offer's address is added, anything else is
        left alone (the bot has no conversation to hold)."""
        message = getattr(update, "effective_message", None)
        await self._add_from_text(update, getattr(message, "text", "") or "",
                                  usage=False)

    async def _add_from_text(self, update, text: str, *, usage: bool) -> None:
        """Adds the offer at the first address in `text`, privately, for the
        account of this chat: the service the board's « Add an offer » uses
        (`manual_offer`), same SSRF guard, same budget, same dedup. Handy on
        the phone, where an offer is found in a browser and shared to the
        bot (audit, "this quarter", project 2)."""
        user = self._user_of(update)
        if user is None:
            return
        lang = user_language(user)
        out = self._out(user)
        found = _URL.search(text or "")
        if found is None:
            if usage:
                await out.send_text(gettext(lang, "Usage: /add <address of an offer>"))
            return
        if self._finance is None:
            await out.send_text(gettext(lang, "Adding offers is not available on this server."))
            return
        try:
            draft = await manual_offer.read_url(found.group(0))
        except manual_offer.ManualOfferError as e:
            await out.send_text(gettext(lang, _MANUAL_REFUSALS.get(
                e.code, "This address cannot be read.")))
            return
        if not draft.title or not draft.company:
            # Nothing to rate without a title and an employer: the board's
            # form asks for them, Telegram would need a dialogue.
            await out.send_text(gettext(
                lang, "I could not read the title and the company on this page. "
                "Add it from the board, « Add an offer », where you can type them."))
            return
        fields = manual_offer.clean_fields(draft.as_dict())
        job_id, created = await manual_offer.add(
            self._db, self._llm, user, draft.url, fields,
            finance=self._finance, search=self._search)
        job = self._db.get_by_id(job_id)
        score = self._shown_scores(user, [job]).get(job_id) if job else None
        head = gettext(lang, "✅ Added to your workbench" if created
                       else "Already in your offers")
        line = f"{head}: <b>{_e(fields['title'])}</b> @ {_e(fields['company'])}"
        if score is not None:
            line += f" — <b>{score}/100</b>"
        link = board_link(job) if job else None
        if link:
            line += f'\n<a href="{_attr(link)}">' + gettext(lang, "🗂 Open in the board") + "</a>"
        await out.send_text(line)

    async def cmd_pause(self, update, context):
        user = self._user_of(update)
        if user is None:
            return
        # The pause belongs to this account: one person's /pause no longer
        # cuts the others' alerts.
        set_paused(self._db, user.id, True)
        await self._out(user).send_text(gettext(
            user_language(user),
            "🔕 Notifications and email reading paused. Offer collection "
            "goes on; emails wait at Gmail and will be read on resuming. "
            "/resume to resume."))

    async def cmd_resume(self, update, context):
        user = self._user_of(update)
        if user is None:
            return
        set_paused(self._db, user.id, False)
        await self._out(user).send_text(gettext(user_language(user),
                                                "🔔 Notifications back on."))

    async def cmd_stats(self, update, context):
        user = self._user_of(update)
        if user is None:
            return
        lang = user_language(user)
        out = self._out(user)
        recent = self._db.get_recent(hours=24 * 7)
        reasons = self._db.get_filter_reason_counts(hours=24 * 7)
        paused = is_paused(self._db, user.id)

        lines = [
            gettext(lang, "📈 <b>Stats — last 7 days</b>") + "\n",
            gettext(lang, "Offers kept: {n}", n=len(recent)),
            gettext(lang, "Notifications: {state}",
                    state=gettext(lang, "notifications|paused") if paused
                    else gettext(lang, "notifications|on")),
            "\n" + gettext(lang, "<b>Rejections by reason:</b>"),
        ]
        lines += [f"  {reason} — {count}" for reason, count in list(reasons.items())[:12]]
        if not reasons:
            lines.append("  " + gettext(lang, "(none)"))

        lines.append("\n" + gettext(lang, "<b>Salary estimates:</b>"))
        lines.append(self._salary_bias_line(lang))
        await out.send_text("\n".join(lines))

    def _salary_bias_line(self, language: str | None = None) -> str:
        """Makes visible the gap between what the model estimates and
        reality."""
        observations = [
            (estimate, self._to_eur(published, currency), currency)
            for estimate, published, currency in self._db.get_salary_observations()
        ]
        factors = measure_bias_by_market(observations)
        mine = expected_currency("ES")  # target market: the euro area

        counts: dict[str, int] = {}
        for estimate, published, currency in observations:
            if estimate and published:
                code = (currency or "EUR").upper()
                counts[code] = counts.get(code, 0) + 1

        lines = []
        for market, n in sorted(counts.items(), key=lambda kv: -kv[1]):
            factor = factors.get(market)
            if factor is None:
                lines.append("  " + gettext(
                    language, "{market}: {n} obs, not enough ({min} needed)",
                    market=market, n=n, min=MIN_SAMPLES))
            else:
                gap = round(abs(factor - 1) * 100)
                if factor > 1:
                    lines.append("  " + gettext(
                        language, "{market}: overestimates by {gap} % over "
                                  "{n} obs", market=market, gap=gap, n=n))
                else:
                    lines.append("  " + gettext(
                        language, "{market}: underestimates by {gap} % over "
                                  "{n} obs", market=market, gap=gap, n=n))

        if not lines:
            lines.append("  " + gettext(
                language, "no ad with a published salary yet"))

        if mine in factors:
            lines.append("  " + gettext(language,
                                        "correction applied to your offers"))
        else:
            lines.append("  " + gettext(
                language,
                "no correction applied: nothing measured on the European "
                "market, and a factor from elsewhere would degrade the "
                "estimate"))
        return "\n".join(lines)

    async def cmd_rescore(self, update, context):
        """Re-apply the current weights to every posting already scored.

        Costs nothing — the model's axes are stored — so a change to weights,
        to seniority_penalty or to the cost table can be judged against the
        whole corpus instead of being waited out on new arrivals.
        """
        user = await self._admin_of(update)
        if user is None:
            return
        lang = user_language(user)
        out = self._out(user)
        if self._search is None or self._finance is None:
            await out.send_text(gettext(
                lang, "Rescore unavailable: configuration not loaded."))
            return

        if getattr(self._search, "multi_user_scoring", False):
            # Flag raised, the old rescore would overwrite the owner's mirror
            # with the old prompt's axes.
            await self._rescore_multi_user(out, lang)
            return

        jobs = self._db.get_scored_jobs()
        moves: list[tuple[int, object]] = []
        for job in jobs:
            before = job.score or 0
            # The employer's rating is applied to the stock too: otherwise,
            # only upcoming offers would have benefited from the name index.
            if self._employer_tiers is not None:
                job.tier = self._employer_tiers.tier_for(job)
            after = rescore(job, self._finance, self._search.weights,
                            self._search.seniority_penalty,
                            self._search.tier_bonus,
                            getattr(self._search, "mission_terms", None),
                            getattr(self._search, "work_mode_penalty", None),
                            prefs=getattr(self._search, "preferences", None))
            if after is None:
                continue
            self._db.update_scores(job)
            if after != before:
                moves.append((after - before, job))

        above_alert = sum(
            1 for j in jobs
            if (j.score or 0) >= self._search.alert_threshold
        )
        above_digest = sum(
            1 for j in jobs
            if (j.score or 0) >= self._search.digest_threshold
        )

        lines = [
            gettext(lang, "♻️ <b>Rescore</b>") + "\n",
            gettext(lang, "{n} offer(s) recomputed, {moved} score(s) changed",
                    n=len(jobs), moved=len(moves)),
            gettext(lang, "Above the alert threshold ({threshold}): {n}",
                    threshold=self._search.alert_threshold, n=above_alert),
            gettext(lang, "Above the digest threshold ({threshold}): {n}",
                    threshold=self._search.digest_threshold, n=above_digest),
        ]

        risers = sorted(moves, key=lambda m: -m[0])[:5]
        if risers:
            lines.append("\n" + gettext(lang, "<b>Biggest rises:</b>"))
            lines += [
                f"  +{delta} → {job.score}/100 — {_e(job.title)} @ {_e(job.company)}"
                for delta, job in risers
            ]
        await out.send_text("\n".join(lines))

    async def _rescore_multi_user(self, out: UserChannel,
                                  language: str | None = None):
        """Stage 2 of every active user, then the mirror. Zero model calls."""
        users = user_prefs.served(self._db,
                                  UserRepository(self._db).list_active())
        total = sum(personal_scoring.rescore_user(self._db, user.id, self._finance)
                    for user in users)
        UserScores(self._db).mirror_to_jobs(OWNER_USER_ID)
        await out.send_text(gettext(
            language,
            "Multi-user rescore: {n} row(s) recomputed for {users} user(s), "
            "with no model call.", n=total, users=len(users)))

    async def cmd_skills(self, update, context):
        """What the retained postings ask for and the profile does not have."""
        user = await self._admin_of(update)
        if user is None:
            return
        lang = user_language(user)
        out = self._out(user)
        days = _int_arg(context, default=90)
        skills, considered = self._db.get_missing_skills(days=days)

        if not considered:
            await out.send_text(gettext(
                lang, "No offer kept over {days} days: nothing to measure.",
                days=days))
            return

        lines = [
            gettext(lang, "🎓 <b>Missing skills — last {days} days</b>",
                    days=days),
            gettext(lang, "Measured on {n} kept offer(s)", n=considered) + "\n",
        ]
        if not skills:
            lines.append(gettext(
                lang, "None: the kept offers ask for nothing new."))
        lines += [
            f"  <b>{round(100 * n / considered)} %</b> — {_e(name)} ({n})"
            for name, n in skills[:15]
        ]
        await out.send_text("\n".join(lines))

    async def cmd_market(self, update, context):
        """Which configured boards actually open roles he could take
        (/market).

        The list of boards is a bet, and until now nothing said which half of
        it paid off. A board that has published nothing relevant in six months
        is either wrongly configured or wrongly chosen.
        """
        user = await self._admin_of(update)
        if user is None:
            return
        lang = user_language(user)
        out = self._out(user)
        days = _int_arg(context, default=180)
        activity = self._db.get_board_activity(days=days)

        configured = {c.board.lower(): c for c in self._companies}
        active = sorted(
            ((board, stats) for board, stats in activity.items()
             if stats["retained"] > 0),
            key=lambda item: -item[1]["retained"],
        )

        lines = [gettext(lang, "🗺 <b>Market — last {days} days</b>",
                         days=days) + "\n"]
        if not active:
            lines.append(gettext(lang, "No board produced a kept offer."))
        else:
            lines.append(gettext(lang, "<b>Boards that hire:</b>"))
            lines += [
                "  " + gettext(lang, "<b>{kept}</b> kept / {seen} seen",
                               kept=stats["retained"], seen=stats["seen"])
                + f" — {_e(board)}"
                + (gettext(lang, ", {n} cities", n=stats["cities"])
                   if stats["cities"] > 1 else "")
                for board, stats in active[:15]
            ]

        silent = sorted(
            board for board in configured
            if activity.get(board, {}).get("retained", 0) == 0
        )
        if silent:
            lines.append("\n" + gettext(
                lang, "<b>Silent ({n}/{total}):</b>",
                n=len(silent), total=len(configured)))
            shown = ", ".join(silent[:25])
            suffix = "…" if len(silent) > 25 else ""
            lines.append(f"  {_e(shown)}{suffix}")
            lines.append("  " + gettext(
                lang, "<i>Nothing kept over the period: board wrongly "
                      "identified, or a company that does not hire for your "
                      "profile.</i>"))
        lines += _plan_lines(search_plan.run_stats(self._db), lang)
        await out.send_text("\n".join(lines))

    async def cmd_recheck(self, update, context):
        """Judges the kept offers again against today's rules.

        The opposite of /reconsider, which can only propagate a widening. A
        tightening — going from Europe to France, excluding a title — never
        reached what had already been accepted: those offers kept
        `filter_reason` NULL and went on feeding the digest.
        """
        user = await self._admin_of(update)
        if user is None:
            return
        lang = user_language(user)
        out = self._out(user)
        await out.send_text(gettext(lang, "Checking the stock again…"))
        multi_user = bool(getattr(self._search, "multi_user_scoring", False))
        # Same rules as collection: on the multi-user path only those that
        # depend on no account; the others are each account's.
        reasons = self._db.recheck_accepted(
            self._search,
            esn_ok_cdi=(multi_user and personal_scoring.esn_cdi_tolerated(self._db)),
            multi_user=multi_user,
        )
        if multi_user:
            # Each account's rules: the consultancy fact refreshed, then every
            # account's scores recomputed with no model call.
            flagged = self._db.refresh_esn_flags(
                list(getattr(self._search, "esn", []) or []))
            rescored = 0
            if self._finance is not None:
                for account in user_prefs.served(self._db, self._users.list_active()):
                    rescored += personal_scoring.rescore_user(
                        self._db, account.id, self._finance)
            await out.send_text(gettext(
                lang, "{flagged} offer(s) newly recognised as consultancies; "
                      "{rescored} personal score(s) recomputed.",
                flagged=flagged, rescored=rescored))
        total = sum(reasons.values())
        if not total:
            await out.send_text(gettext(
                lang, "Nothing to remove: the whole stock passes the current "
                      "rules."))
            return
        detail = "\n".join(
            f"  {reason} : {n}" for reason, n in
            sorted(reasons.items(), key=lambda kv: -kv[1])
        )
        await out.send_text(gettext(
            lang,
            "{n} offer(s) removed from the stock, now outside the rules:\n"
            "{detail}\n\n<i>They keep their reason: /reconsider brings them "
            "back if the rule loosens.</i>", n=total, detail=detail))

    async def cmd_reconsider(self, update, context):
        """Re-submit rule-rejected postings to the rules as they stand today.

        The stored rejection freezes the verdict of the config in force that
        day, and the cycle checks `exists` before filtering — so widening a
        signal or dropping an excluded title only ever reached postings not
        yet collected. This is what makes such a change apply to the ads
        already online.
        """
        user = await self._admin_of(update)
        if user is None:
            return
        lang = user_language(user)
        out = self._out(user)

        args = getattr(context, "args", None) or []
        prefix = str(args[0]).strip().lower().rstrip(":") if args else None
        if prefix and prefix not in _RULE_PREFIXES:
            await out.send_text(gettext(
                lang, "Unknown reason. Usage: /reconsider [{prefixes}]",
                prefixes=" | ".join(sorted(_RULE_PREFIXES))))
            return

        dropped = self._db.forget_rule_rejections(prefix)
        scope = (gettext(lang, "reason “{prefix}”", prefix=prefix) if prefix
                 else gettext(lang, "all rule reasons"))

        await out.send_text(gettext(
            lang,
            "🔄 <b>Reconsideration</b>\n\n"
            "{n} offer(s) forgotten — {scope}.\n"
            "They will go through the filters again at the next cycle, within "
            "6 h at the latest. Filtering is local: only those that now pass "
            "cost a model call.\n\n"
            "<i>The rejection reasons of /stats start again from zero and "
            "will be rebuilt at the same time.</i>", n=dropped, scope=scope))

    def _to_eur(self, amount, currency):
        if self._finance is None:
            return amount if (currency or "EUR").upper() == "EUR" else None
        from src.scorer import to_eur

        return to_eur(amount, currency, self._finance)

    # --- wiring --------------------------------------------------------------

    def build_application_handler(self, token: str) -> Application:
        app = Application.builder().token(token).build()
        app.add_handler(CallbackQueryHandler(self.on_callback))
        app.add_handler(CommandHandler("start", self.cmd_start))
        app.add_handler(CommandHandler("top", self.cmd_top))
        app.add_handler(CommandHandler("search", self.cmd_search))
        app.add_handler(CommandHandler("pause", self.cmd_pause))
        app.add_handler(CommandHandler("resume", self.cmd_resume))
        app.add_handler(CommandHandler("stats", self.cmd_stats))
        app.add_handler(CommandHandler("rescore", self.cmd_rescore))
        app.add_handler(CommandHandler("skills", self.cmd_skills))
        # The French names stay: they are in people's habits and in old
        # messages. The English ones are what the messages now mention.
        app.add_handler(CommandHandler(["market", "marche"], self.cmd_market))
        app.add_handler(CommandHandler("reconsider", self.cmd_reconsider))
        app.add_handler(CommandHandler("recheck", self.cmd_recheck))
        app.add_handler(CommandHandler(["tracking", "suivi"], self.cmd_tracking))
        app.add_handler(CommandHandler(["language", "langue"],
                                       self.cmd_language))
        app.add_handler(CommandHandler(["add", "ajouter"], self.cmd_add))
        # Last: a plain text that carries an address is an offer to add.
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,
                                       self.on_text))
        return app
