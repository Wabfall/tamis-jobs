"""Reminders at J+7 and J+14, and the interviews as a calendar (UX phase 3).

Sending an application sets a reminder a week later
(`database.FOLLOW_UP_DAYS`). The
board used to show that date and nothing more: once the day passed, it kept
saying "follow up now" forever, and a second reminder had to be planned by
hand. Here a reminder has a rank: the first at J+7, the second at J+14, then
the board stops asking — two unanswered reminders is the usual point where
one moves on.

The interviews are exported as iCalendar (RFC 5545): a file every calendar
application opens, without granting the board any access to it.
"""
from datetime import date, datetime, timedelta, timezone

# The second reminder, counted from the day the application left.
SECOND_DAYS = 14
# A second reminder is never asked sooner than this after the first one:
# following up on Friday after a late first reminder on Wednesday reads as
# pressure, not as a reminder.
MIN_GAP_DAYS = 4
# How many reminders the board asks for, at most.
MAX_REMINDERS = 2
# An interview lasts this long in the calendar when nothing else is said.
INTERVIEW_MINUTES = 60


def _day(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def reminder_view(row: dict, today: date) -> dict:
    """What the board shows of one reminder: its date, its rank (1 or 2),
    how many days ago the application left, and whether it is due."""
    due = _day(row["due"])
    sent = _day(row.get("sent_at"))
    return {
        "due": row["due"],
        "step": min(MAX_REMINDERS, (row.get("done") or 0) + 1),
        "sent_days": (today - sent).days if sent else None,
        "late": due is not None and due <= today,
    }


def reminders(db, user_id: int, today: date) -> dict[str, dict]:
    """job id -> `reminder_view`, for the applications still waiting."""
    return {row["job_id"]: reminder_view(row, today)
            for row in db.get_reminders(user_id=user_id)
            if row["status"] in ("sent", "acknowledged")}


def next_after(done: int, sent: date | None, today: date) -> date | None:
    """The date of the next reminder once `done` were sent, or None.

    After the first: J+14 from sending, but never within `MIN_GAP_DAYS` of
    today. After the second: none.
    """
    if done >= MAX_REMINDERS:
        return None
    base = (sent or today) + timedelta(days=SECOND_DAYS)
    return max(base, today + timedelta(days=MIN_GAP_DAYS))


def mark_done(db, job_id: str, *, user_id: int, today: date) -> dict | None:
    """The reader followed up: count it, plan the next one (or none).

    None if there is no application waiting for a reply.
    """
    row = next((r for r in db.get_reminders(user_id=user_id)
                if r["job_id"] == job_id), None)
    if row is None:
        app = db.get_application(job_id, user_id=user_id)
        if app is None or app["status"] not in ("sent", "acknowledged"):
            return None
        # A reminder cleared by hand, then sent anyway: it still counts.
        row = {"job_id": job_id, "due": None, "done": app["follow_ups_done"],
               "status": app["status"], "sent_at": app["status_at"]}
    if row["status"] not in ("sent", "acknowledged"):
        return None
    done = (row.get("done") or 0) + 1
    upcoming = next_after(done, _day(row.get("sent_at")), today)
    db.record_follow_up(job_id, upcoming.isoformat() if upcoming else None,
                        user_id=user_id)
    return {"follow_up_at": upcoming.isoformat() if upcoming else None,
            "follow_ups_done": done}


# --- iCalendar ---------------------------------------------------------------

def _escape(text: str) -> str:
    """TEXT value escaping (RFC 5545 §3.3.11)."""
    return (str(text).replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n"))


def _fold(line: str) -> list[str]:
    """Lines of at most 75 octets, continued by a space (§3.1)."""
    out, current = [], ""
    for char in line:
        if len((current + char).encode("utf-8")) > 75:
            out.append(current)
            current = " " + char
        else:
            current += char
    out.append(current)
    return out


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def parse_instant(value: str) -> datetime:
    """An ISO instant with its offset, as the page sends it; ValueError if
    it has none (a wall time without a zone would land an hour off)."""
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError("instant without offset")
    return moment.astimezone(timezone.utc)


def calendar(interviews: list[dict], *, user_id: int, board_url: str = "",
             title: str = "Interview", now: datetime | None = None) -> str:
    """A VCALENDAR holding one VEVENT per interview.

    The UID is stable per account and offer: importing the file again moves
    the event instead of duplicating it. `title` is the summary's prefix, in
    the reader's language.
    """
    stamp = _stamp(now or datetime.now(timezone.utc))
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0",
             "PRODID:-//job-hunter//board//EN", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH"]
    for item in interviews:
        start = parse_instant(item["interview_at"])
        end = start + timedelta(minutes=INTERVIEW_MINUTES)
        link = (f"{board_url.rstrip('/')}/board?job={item['job_id']}"
                if board_url else item.get("url") or "")
        description = " — ".join(part for part in (
            item.get("title"), item.get("company")) if part)
        if item.get("url"):
            description += "\n" + item["url"]
        event = ["BEGIN:VEVENT",
                 f"UID:interview-{user_id}-{item['job_id']}@job-hunter",
                 f"DTSTAMP:{stamp}", f"DTSTART:{_stamp(start)}",
                 f"DTEND:{_stamp(end)}",
                 "SUMMARY:" + _escape(f"{title} — {item.get('company') or ''}"
                                      .rstrip(" —")),
                 "DESCRIPTION:" + _escape(description)]
        if item.get("interview_place"):
            event.append("LOCATION:" + _escape(item["interview_place"]))
        if link:
            event.append("URL:" + link)
        event.append("END:VEVENT")
        lines += event
    lines.append("END:VCALENDAR")
    return "\r\n".join(folded for line in lines for folded in _fold(line)) + "\r\n"
