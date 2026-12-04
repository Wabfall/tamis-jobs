"""The rounds of an application's interview process (2026-12-04).

"Interview" said nothing of where one stands: processes run three to six
rounds and differ by company — a first call with HR, a manager, a technical
interview, a case study, the team, a final one. Each application keeps its own
list, edited by hand on the board, and an invitation read in the mailbox adds
the next round itself, its kind guessed from the email's words.

Stored as JSON on the application (`applications.rounds`): a short list, read
and written whole. The soonest dated round still ahead is mirrored into
`interview_at`, which the calendar link, the morning recap and the reminder
the day before already read.
"""
import re
from datetime import datetime, timedelta, timezone

# The usual kinds, in the order they tend to come. "interview" is the
# undecided one; "custom" carries its own label.
KINDS = ("hr", "manager", "technical", "case", "team", "final", "interview", "custom")
MAX_ROUNDS = 12
MAX_LABEL = 60

# Most specific first: "technical test" is a case study before it is a
# technical interview; "final interview with the CTO" is final.
_CUES = (
    ("case", r"case stud|cas pratique|test technique|technical test|take[- ]home|exercice|"
             r"exercise|coding test|test en ligne|online test|hackerrank|codingame|codility"),
    ("final", r"final|dernier entretien|last round|derni[eè]re [ée]tape"),
    ("technical", r"technique|technical|live coding|system design|pair programming"),
    ("team", r"team fit|culture fit|l'[ée]quipe|the team|team interview|vos futurs coll"),
    ("manager", r"manager|n\+1|hiring lead|responsable d'[ée]quipe|head of"),
    ("hr", r"\brh\b|\bhr\b|talent|recruteu?r|recruiter|premier [ée]change|first call|"
           r"phone screen|screening|pr[ée]-qualification|appel de d[ée]couverte"),
)


def guess_kind(text: str) -> str:
    lowered = (text or "").lower()
    for kind, cue in _CUES:
        if re.search(cue, lowered):
            return kind
    return "interview"


def _instant(value) -> str | None:
    if value in (None, ""):
        return None
    moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError("an instant needs its offset")
    return moment.astimezone(timezone.utc).isoformat(timespec="minutes")


def normalise(rounds) -> list[dict]:
    """The list as stored, or ValueError with a short reason."""
    if not isinstance(rounds, list) or len(rounds) > MAX_ROUNDS:
        raise ValueError(f"a list of at most {MAX_ROUNDS} rounds")
    out = []
    for item in rounds:
        if not isinstance(item, dict):
            raise ValueError("each round is an object")
        kind = item.get("kind", "interview")
        if kind not in KINDS:
            raise ValueError(f"unknown kind: {kind!r}")
        label = str(item.get("label") or "").strip()[:MAX_LABEL]
        if kind == "custom" and not label:
            raise ValueError("a custom round needs a label")
        try:
            at = _instant(item.get("at"))
        except ValueError:
            raise ValueError("at: an ISO instant with its offset") from None
        entry = {"kind": kind, "label": label, "at": at, "done": item.get("done") is True}
        source = item.get("source")
        if source in ("web", "mail"):
            entry["source"] = source
        if isinstance(item.get("mail"), str):
            entry["mail"] = item["mail"][:200]
        out.append(entry)
    return out


def next_interview(rounds: list[dict], now: datetime | None = None) -> str | None:
    """The soonest round still ahead that has a date, as stored."""
    now = now or datetime.now(timezone.utc)
    ahead = [r["at"] for r in rounds
             if r.get("at") and not r.get("done")
             and datetime.fromisoformat(r["at"]) >= now - timedelta(hours=12)]
    return min(ahead) if ahead else None


def add_from_mail(rounds: list[dict], *, message_id: str, text: str) -> list[dict] | None:
    """The list with the round an invitation announces, or None if this
    email already added one. The rounds before it are taken as done: an
    invitation to the next step says the previous one is behind."""
    if any(r.get("mail") == message_id for r in rounds):
        return None
    updated = [dict(r, done=True) if not r.get("done") and (
        not r.get("at") or datetime.fromisoformat(r["at"]) < datetime.now(timezone.utc))
        else r for r in rounds]
    updated.append({"kind": guess_kind(text), "label": "", "at": None, "done": False,
                    "source": "mail", "mail": message_id})
    return updated[-MAX_ROUNDS:]
