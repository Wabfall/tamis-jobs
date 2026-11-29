import html as _html
import io
import logging
import asyncio
import os
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from src import applications
from src.i18n import N_, gettext, ngettext
from src.models import Job
from src.scorer import effective_seniority, is_mission
from src.workmode import LABELS as WORK_MODE_LABELS, detect_work_mode

logger = logging.getLogger(__name__)

# Every message takes a `language` ("fr", "en"; None means the default
# language): the reader's, read from their account by the caller.

# Telegram caps at about one message per second to a given conversation.
# 1.1 s leaves a margin without making a five-offer digest noticeably
# slower.
_MIN_SEND_INTERVAL = 1.1

# Telegram refuses a message beyond 4096 characters, and the caller dies with
# it: a command composing its reply in a single send then returns nothing at
# all — precisely to whoever has the most to show.
TELEGRAM_LIMIT = 4096

_THEME_EMOJI = {"music": "🎵", "football": "⚽", "data": "📊", "prestige": "⭐"}

_COUNTRY_FLAGS = {
    "ES": "🇪🇸", "FR": "🇫🇷", "PT": "🇵🇹", "IT": "🇮🇹", "DE": "🇩🇪",
    "NL": "🇳🇱", "BE": "🇧🇪", "AT": "🇦🇹", "CH": "🇨🇭", "IE": "🇮🇪",
    "DK": "🇩🇰", "SE": "🇸🇪", "NO": "🇳🇴", "FI": "🇫🇮", "EE": "🇪🇪",
    "CZ": "🇨🇿", "PL": "🇵🇱", "GR": "🇬🇷", "HR": "🇭🇷", "GB": "🇬🇧",
}


def _e(text: Any) -> str:
    """Escape for Telegram HTML *element content*.

    quote=False is deliberate: Telegram only requires &, < and > to be
    escaped, and escaping apostrophes turns ordinary French text into
    "Pipeline d&#x27;ecoutes".
    """
    return _html.escape(str(text or ""), quote=False)


def _attr(text: Any) -> str:
    """Escape for an HTML *attribute*, where quotes must not survive."""
    return _html.escape(str(text or ""), quote=True)


def split_for_telegram(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """A text in as many messages as Telegram's limit requires.

    Split, not truncated: what is tracked must stay readable in full.
    Truncating would silently drop the oldest applications — those waiting
    the longest, hence those calling for a follow-up.

    The cut falls on a line break, so that an application is never cut in
    two. A single line longer than the limit offers nothing to cut cleanly:
    it is sliced flush, which beats composing a chunk Telegram will refuse.
    """
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


_HOUSING_LABELS = {
    1: N_("easy"), 2: N_("fairly simple"), 3: N_("tight"),
    4: N_("very tight"), 5: N_("jungle"),
}

# What each status means, in plain words. Here rather than in the bot:
# /suivi, the morning recap and the proposals all three show them, and three
# vocabularies for six statuses would end up diverging.
STATUS_LABELS = {
    "prepared": N_("📄 File ready, not sent yet"),
    "sent": N_("✅ Application sent"),
    "acknowledged": N_("📨 Acknowledgement of receipt"),
    "interview": N_("🗣 Interview ahead"),
    "answered": N_("💬 Reply received"),
    "offer": N_("🎁 Job offer received"),
    "accepted": N_("🤝 Offer accepted"),
    "rejected": N_("🚫 Rejected or dropped"),
    "withdrawn": N_("↩️ Withdrawn by you"),
}

# What an email announces, said in a phrase rather than an intent code.
_INTENT_WORDS = {
    "acknowledgement": N_("an acknowledgement of receipt"),
    "interview": N_("an invitation to an interview"),
    "rejection": N_("a rejection"),
}


def status_label(status: str | None, language: str | None = None) -> str:
    """A status in plain words, or the raw status if unknown."""
    if status in STATUS_LABELS:
        return gettext(language, STATUS_LABELS[status])
    return str(status)


def _intent_words(intent: str, language: str | None) -> str:
    return gettext(language, _INTENT_WORDS.get(intent, N_("a message")))


def _salary_line(job: Job, language: str | None = None) -> str | None:
    if job.salary_min is None:
        return None
    low = f"{job.salary_min // 1000}k"
    high = f"{job.salary_max // 1000}k" if job.salary_max else low
    salary_range = low if low == high else f"{low}-{high}"
    if not job.salary_is_estimated:
        return gettext(language, "💶 Advertised salary: {range}€",
                       range=salary_range)
    confidence = {"high": N_("high confidence"),
                  "medium": N_("medium confidence"),
                  "low": N_("low confidence")}.get(job.salary_confidence or "")
    suffix = f", {gettext(language, confidence)}" if confidence else ""
    return gettext(language,
                   "💶 ≈ {range}€ <i>(estimated{suffix}, not advertised)</i>",
                   range=salary_range, suffix=suffix)


def _housing_line(job: Job, language: str | None = None) -> str | None:
    if job.housing_difficulty is None:
        return None
    label = _HOUSING_LABELS.get(job.housing_difficulty)
    line = gettext(language, "🏠 Housing: {label} ({level}/5)",
                   label=gettext(language, label) if label else "?",
                   level=job.housing_difficulty)
    if job.housing_note:
        line += f"\n   <i>{_e(job.housing_note)}</i>"
    return line


# The city the disposable income is compared with (`finance.baseline_city`),
# as the messages name it. Set at start (`set_baseline_city`); empty, the
# messages say "your reference city".
_BASELINE_CITY = ""


def set_baseline_city(name: str | None) -> None:
    global _BASELINE_CITY
    _BASELINE_CITY = (name or "").replace("_", " ").strip().title()


def _delta_line(job: Job, language: str | None = None) -> str:
    """The figure the decision is made on — so it must say where it comes
    from.

    The disposable income derives from the salary, which almost always comes
    from a model estimate. The salary line said so, this one did not: the
    only truly decisive figure of the message read like a fact.
    """
    if job.net_delta_eur is None:
        return gettext(language, "💰 Disposable income: cannot be estimated "
                                 "(salary or city unknown)")
    sign = "+" if job.net_delta_eur >= 0 else ""
    origin = (gettext(language, " <i>(on an estimated salary)</i>")
              if job.salary_is_estimated else "")
    city = _BASELINE_CITY or gettext(language, "your reference city")
    return gettext(language,
                   "💰 Disposable income: {sign}{delta} €/month vs "
                   "{city}{origin}",
                   sign=sign, delta=job.net_delta_eur, city=city, origin=origin)


def _contract_line(job: Job, language: str | None = None) -> str:
    """Mission or job, said plainly and before anything else.

    The field was collected, stored, and appeared nowhere: only a line in
    EUR/day hinted it was a mission, and a third of missions publish no
    rate. So nothing told a permanent job from a six-month mission in the
    same digest.

    Second line, right under the header: it is the first thing to know to
    decide whether to read on at all.
    """
    if job.contract == "contractor":
        return gettext(language, "🧾 <b>Freelance mission</b>")
    return gettext(language, "🧾 <b>Permanent job</b>")


def _tjm_line(job: Job, language: str | None = None) -> str | None:
    """A mission's rate, which appeared nowhere.

    Free-Work and Welcome to the Jungle publish the day rate as a structured
    field, it was collected and stored — then neither shown nor scored. A
    mission at 700 € and one at 300 € thus arrived in the same message, with
    the same score.
    """
    if job.tjm_min is None and job.tjm_max is None:
        return None
    low, high = job.tjm_min, job.tjm_max
    if low and high and low != high:
        rate = gettext(language, "{low}-{high} €/d", low=low, high=high)
    else:
        rate = gettext(language, "{rate} €/d", rate=low or high)

    details = []
    if job.duration_months:
        details.append(ngettext(language, job.duration_months,
                                "{n} month", "{n} months"))
    if job.renewable:
        details.append(gettext(language, "renewable"))
    suffix = f" · {', '.join(details)}" if details else ""
    return gettext(language, "💼 Mission: <b>{rate}</b>{suffix}",
                   rate=rate, suffix=suffix)


_SENIORITY_LABELS = {
    "under": N_("offer more senior than the profile"),
    "over": N_("offer below the profile's level"),
}


def _axes_line(job: Job, language: str | None = None) -> str | None:
    """The detail per axis — without it, a 68/100 cannot be explained.

    A score assembled from five axes, a seniority penalty and an employer
    bonus was only shown as its total: no way to know whether an offer fell
    short on stack or on money, so no way to tune anything from what one
    reads.
    """
    parts = []
    for label, value in (
        (N_("growth"), job.score_growth), (N_("stack"), job.score_stack),
        (N_("passion"), job.score_passion), (N_("money"), job.score_money),
        (N_("housing"), job.score_housing),
    ):
        if value is not None:
            parts.append(f"{gettext(language, label)} {value}")
    if not parts:
        return None

    line = "📊 " + " · ".join(parts)
    extras = []
    label = _SENIORITY_LABELS.get(
        effective_seniority(job.title, job.seniority_fit) if job.seniority_fit else ""
    )
    if label:
        extras.append(gettext(language, label))
    # The tier shows on every offer, not only on S/A: it appeared on 4 % of
    # messages, and a tier one never sees tells nothing. On a mission it is
    # left out, because it then carries the name of the intermediary
    # publishing, not that of the client.
    if is_mission(job):
        extras.append(gettext(language, "freelance"))
    else:
        extras.append(gettext(language, "tier {tier}",
                              tier=(job.tier or "C").upper()))
    if extras:
        line += f"\n   <i>{_e(' · '.join(extras))}</i>"
    return line


def _skills_line(job: Job, language: str | None = None) -> str | None:
    """What the offer requires and the profile lacks — so the effort to plan."""
    if not job.missing_skills:
        return None
    return gettext(language, "🎓 To fill in: {skills}",
                   skills=_e(", ".join(job.missing_skills[:6])))


def format_source_event(event: str, name: str, error: str,
                        alternatives: list, language: str | None = None) -> str:
    """The single message of a source's change of state.

    A dead board says what to do with config.yml: either the replacement
    line found, or that there is no alternative — in both cases, nothing
    more will arrive on the subject until it may come back.
    """
    if event == "recovered":
        return gettext(language, "✅ Source back: <code>{name}</code>",
                       name=_e(name))
    if event == "failing":
        return (
            gettext(language, "⚠️ Source failing for two days: "
                              "<code>{name}</code>", name=_e(name)) + "\n"
            f"{_e(error[:200])}\n"
            + gettext(language, "<i>No other message until it comes back.</i>")
        )
    lines = [
        gettext(language, "🪦 Dead board: <code>{name}</code>", name=_e(name)),
        _e(error[:200]),
        gettext(language, "Set aside, tested again once a day."),
    ]
    if alternatives:
        best = max(alternatives, key=lambda alt: alt.postings)
        lines.append("\n" + gettext(
            language,
            "🔎 Found elsewhere: <b>{board}</b> ({postings} offers). Line for "
            "config.yml:\n<code>{line}</code>",
            board=f"{_e(best.ats)}/{_e(best.slug)}", postings=best.postings,
            line=_e(best.config_line())))
    else:
        lines.append("\n" + gettext(
            language,
            "No alternative on Greenhouse, Ashby, Lever or SmartRecruiters: "
            "remove the line from config.yml."))
    return "\n".join(lines)


def board_link(job: Job) -> str | None:
    """The offer on the board, or None when `BOARD_URL` is not set.

    `BOARD_URL` is the public origin of the board (`https://host`, no path):
    the page opens the offer from `?job=` (audit bug 7). Read at each call
    rather than at import, so that a test or a restart picks it up.
    """
    base = (os.environ.get("BOARD_URL") or "").strip().rstrip("/")
    if not base.startswith("https://"):
        return None
    return f"{base}/board?job={quote(job.id)}"


def job_keyboard(job: Job, language: str | None = None) -> InlineKeyboardMarkup:
    link = board_link(job)
    board_row = ([[InlineKeyboardButton(gettext(language, "🗂 Open in the board"),
                                        url=link)]] if link else [])
    rating = [InlineKeyboardButton("👍", callback_data=f"up:{job.id}"),
              InlineKeyboardButton("👎", callback_data=f"down:{job.id}")]
    # The file is written by the model: only where the instance has it.
    if applications.pack() is not None:
        rating.append(InlineKeyboardButton(gettext(language, "📄 Prepare"),
                                           callback_data=f"apply:{job.id}"))
    return InlineKeyboardMarkup([
        rating,
        # Tracking was missing entirely: the tool found offers and wrote
        # letters, then nothing said which one had been sent nor since when
        # it had been waiting.
        [
            InlineKeyboardButton(gettext(language, "✅ Applied"),
                                 callback_data=f"sent:{job.id}"),
            InlineKeyboardButton(gettext(language, "🚫 Rejected"),
                                 callback_data=f"rejected:{job.id}"),
        ],
        *board_row,
    ])


def mail_keyboard(message_id: str,
                  language: str | None = None) -> InlineKeyboardMarkup:
    """The two buttons of a proposal coming from an email.

    The Gmail id travels in `callback_data`, which Telegram caps at 64
    bytes: an id takes about twenty, and both prefixes are short on purpose.
    """
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(gettext(language, "✅ Yes"),
                             callback_data=f"mailok:{message_id}"),
        InlineKeyboardButton(gettext(language, "✖️ No"),
                             callback_data=f"mailno:{message_id}"),
    ]])


def format_mail_proposal(entry: dict, language: str | None = None) -> str:
    """The question asked when the bot is not sure.

    It must be answerable without opening one's mailbox: the email's subject
    and sender are in it in full, and the sentence says where the
    application would go.
    """
    return "\n".join([
        gettext(language, "📬 Is this {what} for <b>{title}</b> @ {company}?",
                what=_intent_words(entry["intent"], language),
                title=_e(entry["title"]), company=_e(entry["company"])),
        f"<i>{_e(entry['subject'])}</i>",
        gettext(language, "from {sender}", sender=_e(entry["sender"])),
        gettext(language, "→ would move to <b>{status}</b>",
                status=_e(status_label(entry["status"], language))),
    ])


def format_mail_applied(entry: dict, language: str | None = None) -> str:
    """A status set on its own, and the email that set it.

    Naming the email, its sender and what it said is what lets one answer
    "why did this application move?" without digging into the database.
    """
    return "\n".join([
        f"🗣 <b>{_e(entry['title'])}</b> @ {_e(entry['company'])} — "
        f"{_e(status_label(entry['status'], language))}",
        f"<i>{_e(entry['subject'])}</i>",
        gettext(language, "from {sender}", sender=_e(entry["sender"])),
    ])


def format_mail_recap(rows: list[dict],
                      language: str | None = None) -> str | None:
    """What moved on its own since yesterday, or None if there is nothing to
    say.

    Attached to the digest rather than sent as it happens: a follow-up that
    notifies on every automatic acknowledgement becomes a source of noise,
    and a source of noise ends up muted. What calls for action arrives at
    once; what informs waits for the morning.

    Interviews are listed anyway, as a reminder: they were announced at the
    time — except when that send failed, and then the most precious message
    of the batch would have been said nowhere. A line read twice costs a
    second; the omission costs an interview.
    """
    moved = [r for r in rows if r.get("applied")
             and r.get("intent") in ("acknowledgement", "interview",
                                     "rejection")]
    if not moved:
        return None

    lines = [ngettext(language, len(moved),
                      "📬 <b>Mailbox</b> — {n} application moved on its own:",
                      "📬 <b>Mailbox</b> — {n} applications moved on their own:")]
    for row in moved:
        what = _intent_words(row["intent"], language)
        if row["intent"] == "interview":
            what = gettext(language, "{what} <i>(reminder)</i>", what=what)
        lines.append(
            f"  {what} — <i>{_e(row['subject'])}</i>\n      "
            + gettext(language, "from {sender}", sender=_e(row["sender"]))
        )
    return "\n".join(lines)


class TelegramNotifier:
    """The transport to Telegram. It no longer knows whom it talks to.

    The chat used to travel with the constructor: a single recipient for the
    whole process. It now travels with each send, and the caller decides —
    the bot answers the chat that called it, the alert loops talk to each
    linked user. The language travels the same way.
    """

    def __init__(self, bot, min_interval: float = _MIN_SEND_INTERVAL):
        self._bot = bot
        # Injectable so that the test suite does not sleep: a real pace would
        # add a second per message sent, to check nothing more. The
        # production value stays the default, so a caller who does not think
        # about it is protected.
        self._min_interval = min_interval
        self._last_send = 0.0
        self._lock = asyncio.Lock()

    async def _pace(self):
        """Spaces out sends, whatever the caller and whatever the chat.

        A single lock rather than one per conversation: Telegram also caps a
        bot's total throughput, and for a few users each one's digest stays
        a matter of seconds.
        """
        if not self._min_interval:
            return
        async with self._lock:
            delay = self._min_interval - (time.monotonic() - self._last_send)
            if delay > 0:
                await asyncio.sleep(delay)
            self._last_send = time.monotonic()

    async def send_alert(self, chat_id: str, job: Job,
                         language: str | None = None):
        await self._send(chat_id, self._format_alert(job, language),
                         reply_markup=job_keyboard(job, language))

    async def send_digest(self, chat_id: str, jobs: list[Job],
                          limit: int = 5,
                          language: str | None = None) -> list[Job]:
        """A header, then one offer per message. Returns those actually sent.

        A compact line allowed neither judging nor acting: each offer arrives
        with the same detail as an alert and its buttons.

        A morning with nothing still sends a message. Silence said two things
        at once — "nothing is above the threshold" and "the bot is down" —
        and nothing allowed telling them apart from Telegram.

        The header also announces the remainder: knowing there are twelve
        more behind today's five is the signal to open /top.
        """
        date_str = datetime.now(timezone.utc).strftime("%d/%m/%Y")
        if not jobs:
            await self._send(chat_id, gettext(
                language,
                "📋 <b>Digest of {date}</b> — nothing above the threshold "
                "today.\n<i>Collection is running. /stats for the volumes, "
                "/market for the sources.</i>", date=date_str))
            return []

        selected = jobs[:limit]
        rest = len(jobs) - len(selected)
        more = ngettext(language, rest,
                        " — {n} more waiting, /top to see them",
                        " — {n} more waiting, /top to see them") if rest else ""
        await self._send(chat_id, ngettext(
            language, len(selected),
            "📋 <b>Digest of {date}</b> — {n} offer to look at{more}",
            "📋 <b>Digest of {date}</b> — {n} offers to look at{more}",
            date=date_str, more=more))
        for rank, job in enumerate(selected, start=1):
            await self._send(
                chat_id,
                self._format_job(job, gettext(
                    language, "{rank}/{total} · Score: {score}/100",
                    rank=rank, total=len(selected), score=job.score), language),
                reply_markup=job_keyboard(job, language),
            )
        return selected

    async def send_error(self, chat_id: str, text: str,
                         language: str | None = None):
        await self._send(chat_id, gettext(language, "⚠️ Source error: {error}",
                                          error=_e(text)))

    async def send_source_event(self, chat_id: str, event: str, name: str,
                                error: str = "", alternatives: list | None = None,
                                language: str | None = None):
        """A source's change of state — never a repetition."""
        await self._send(chat_id, format_source_event(
            event, name, error, alternatives or [], language))

    async def send_health(self, chat_id: str, stats: list[dict[str, Any]],
                          language: str | None = None):
        await self._send(chat_id, self._format_health(stats, language))

    async def send_mail_proposal(self, chat_id: str, entry: dict,
                                 language: str | None = None):
        await self._send(chat_id, format_mail_proposal(entry, language),
                         reply_markup=mail_keyboard(entry["message_id"],
                                                    language))

    async def send_mail_applied(self, chat_id: str, entry: dict,
                                language: str | None = None):
        await self._send(chat_id, format_mail_applied(entry, language))

    async def send_mail_recap(self, chat_id: str, rows: list[dict],
                              language: str | None = None) -> bool:
        """The recap attached to the digest. False when there was nothing."""
        text = format_mail_recap(rows, language)
        if text is None:
            return False
        await self._send(chat_id, text)
        return True

    async def send_text(self, chat_id: str, text: str, reply_markup=None):
        await self._send(chat_id, text, reply_markup=reply_markup)

    async def send_document(self, chat_id: str, content: bytes, filename: str,
                            caption: str):
        await self._bot.send_document(
            chat_id=str(chat_id),
            document=io.BytesIO(content),
            filename=filename,
            caption=caption,
        )

    async def _send(self, chat_id: str, text: str, reply_markup=None):
        # Telegram accepts about one message per second to a given
        # conversation. Beyond that it returns 429, and the caller only logs
        # the failure: the offer stays unalerted and the user sees nothing.
        # The case was not theoretical — a catch-up cycle after adding sources
        # presents hundreds of offers at once, and the alert loop sent them
        # without breathing.
        await self._pace()
        await self._bot.send_message(
            chat_id=str(chat_id),
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=reply_markup,
        )

    def _format_alert(self, job: Job, language: str | None = None) -> str:
        return self._format_job(
            job, gettext(language, "🎯 <b>GREAT OPPORTUNITY</b> — Score: "
                                   "{score}/100", score=job.score), language)

    def format_job(self, job: Job, header: str,
                   language: str | None = None) -> str:
        """Full rendering of an offer. Public: /top uses it too."""
        return self._format_job(job, header, language)

    def _format_job(self, job: Job, header: str,
                    language: str | None = None) -> str:
        flag = _COUNTRY_FLAGS.get(job.country or "", "")
        theme = _THEME_EMOJI.get(job.theme, "📊")
        location = (f"{_e(job.location)} {flag}".strip()
                    or gettext(language, "location not specified"))
        mode = detect_work_mode(job)
        remote = f" · {gettext(language, WORK_MODE_LABELS[mode])}" if mode else ""

        elsewhere = (
            " <i>" + ngettext(language, len(job.also_in),
                              "(+ {n} other city)", "(+ {n} other cities)")
            + "</i>" if job.also_in else ""
        )

        lines = [
            header,
            _contract_line(job, language),
            f"🏢 <b>{_e(job.company)}</b> | 📍 {location}{remote}{elsewhere}",
            _delta_line(job, language),
            f"{theme} {_e(job.title)} | 🗣 {_e((job.language_required or 'en').upper())}",
        ]
        for line in (_tjm_line(job, language), _salary_line(job, language),
                     _housing_line(job, language), _axes_line(job, language),
                     _skills_line(job, language)):
            if line:
                lines.append(line)
        summary = job.summary_in(language) if hasattr(job, "summary_in") else job.summary
        if summary:
            lines.append(f"📝 {_e(summary)}")
        risks = job.risks_in(language) if hasattr(job, "risks_in") else job.risks
        for risk in risks[:3]:
            lines.append(f"⚠️ {_e(risk)}")
        lines.append(f'<a href="{_attr(job.url)}">'
                     + gettext(language, "→ See the offer") + "</a>")
        return "\n".join(lines)

    def _format_health(self, stats: list[dict[str, Any]],
                       language: str | None = None) -> str:
        """Only names what is wrong.

        Forty sources produced forty lines nobody reads: healthy sources fit
        in a count, failures deserve their name and their error message.
        """
        date_str = datetime.now(timezone.utc).strftime("%d/%m/%Y")
        ok = [s for s in stats if s["ok"]]
        down = [s for s in stats if not s["ok"]]
        total = sum(s["count"] for s in ok)

        lines = [
            gettext(language, "📊 <b>Sources — week of {date}</b>",
                    date=date_str),
            gettext(language, "✅ {ok}/{all} sources active, {total} offers in "
                              "the last cycle",
                    ok=len(ok), all=len(stats), total=total),
        ]
        for stat in sorted(down, key=lambda s: s["name"]):
            detail = _e(str(stat.get("error"))[:70])
            last = stat.get("last_ok")
            suffix = gettext(language, " (last OK {date})",
                             date=_e(last)) if last else ""
            lines.append(f"❌ <b>{_e(stat['name'])}</b> — {detail}{suffix}")

        return "\n".join(lines)


class NoChatLinked(RuntimeError):
    """A send to an account that has not linked a Telegram."""


class UserChannel:
    """The notifier seen from a single conversation, with the old signatures.

    `run_collect_cycle`, `send_daily_digest` and `run_mail_sync` call
    `send_alert(job)`, `send_digest(jobs, limit)`, `send_mail_proposal(entry)`.
    Rather than teaching them the chat — and conflicting with the batches
    changing those same functions — they are handed this channel, which also
    carries the reader's language.
    """

    def __init__(self, notifier, chat_id: str | None,
                 language: str | None = None):
        self._notifier = notifier
        self.chat_id = str(chat_id) if chat_id else None
        self.language = language

    def _chat(self) -> str:
        if not self.chat_id:
            raise NoChatLinked("no Telegram account linked to this account")
        return self.chat_id

    async def send_alert(self, job: Job):
        await self._notifier.send_alert(self._chat(), job,
                                        language=self.language)

    async def send_digest(self, jobs: list[Job], limit: int = 5) -> list[Job]:
        return await self._notifier.send_digest(self._chat(), jobs, limit=limit,
                                                language=self.language)

    async def send_mail_proposal(self, entry: dict):
        await self._notifier.send_mail_proposal(self._chat(), entry,
                                                language=self.language)

    async def send_mail_applied(self, entry: dict):
        await self._notifier.send_mail_applied(self._chat(), entry,
                                               language=self.language)

    async def send_mail_recap(self, rows: list[dict]) -> bool:
        return await self._notifier.send_mail_recap(self._chat(), rows,
                                                    language=self.language)

    async def send_text(self, text: str, reply_markup=None):
        await self._notifier.send_text(self._chat(), text,
                                       reply_markup=reply_markup)

    async def send_document(self, content: bytes, filename: str, caption: str):
        await self._notifier.send_document(self._chat(), content, filename,
                                           caption)

    def format_job(self, job: Job, header: str) -> str:
        return self._notifier.format_job(job, header, language=self.language)
