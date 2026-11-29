"""What each source is doing, for the admin page.

Until now the state of the sources was in three places, none of them
readable: `_HEALTH` in memory (lost on every redeployment, only sent to
Telegram), `source_health` (failures only: a success erases the entry) and
`source_rhythm` (the quiet boards). The admin could not answer "is LinkedIn
still bringing anything?" without SSH.

This module keeps the last read of each source in the `state` table, and
merges the three with the offers really stored, into one row per source:
- the job boards (LinkedIn, Indeed, WTTJ, Free-Work, France Travail…) one by
  one, including those switched off in config.yml or missing their secrets:
  "off" must be seen, not guessed from an absence;
- the career pages (ATS, HTML sites) as a count per state, then the rows that
  need a look.

It reads, it decides nothing: collection still follows `source_health` and
`source_rhythm`.
"""
import json
from datetime import datetime, timedelta, timezone

from src import extensions
from src.source_health import SourceHealth
from src.source_rhythm import SourceRhythm

_STATE_KEY = "source_status"

# The states, from the most to the least worrying. The page sorts by this
# order and translates the codes.
OFF = "off"                    # switched off in config.yml
UNCONFIGURED = "unconfigured"  # switched on, but its secrets are missing
DEAD = "dead"                  # 404/410: set aside, tested once a day
FAILING = "failing"            # the last read failed
BLOCKED = "blocked"            # JobSpy: this site refused the last read
STALE = "stale"                # no successful read for over STALE_AFTER
IDLE = "idle"                  # not read last cycle: no account wants it
SLOWED = "slowed"              # quiet, read every 12 or 18 hours
UNKNOWN = "unknown"            # never read since monitoring exists
ACTIVE = "active"
ORDER = (UNCONFIGURED, DEAD, FAILING, BLOCKED, STALE, IDLE, SLOWED, UNKNOWN,
         ACTIVE, OFF)

# Three cycles of six hours, plus slack: a board slowed to eighteen hours
# must not look stale between two reads.
STALE_AFTER = timedelta(hours=26)

# The job boards: everything that is not one employer's career page.
# The core's; an extension adds its own (`extensions.Registry.add_boards`).
_BOARD_LABELS = {
    "francetravail": "France Travail",
    "adzuna": "Adzuna",
    "reed": "Reed",
    "landingjobs": "Landing.jobs",
}
_BOARD_FAMILIES = ("francetravail", "rss", "adzuna", "reed", "landingjobs")


def _families() -> set[str]:
    return set(_BOARD_FAMILIES) | extensions.current().board_families


def _run_name(name: str) -> str:
    """The source that reads a board: itself, or for a family read by one
    source for several sites (`jobspy:linkedin`), the family."""
    family = name.split(":", 1)[0]
    return family if family in extensions.current().multi_site_families else name


def is_board(name: str) -> bool:
    return name.split(":", 1)[0] in _families()


def label(name: str) -> str:
    labels = {**_BOARD_LABELS, **extensions.current().board_labels}
    if name in labels:
        return labels[name]
    family, _, rest = name.partition(":")
    if family == "rss":
        return f"RSS {rest}"
    return name


def declared_boards(config) -> list[tuple[str, bool]]:
    """(name, switched on in config.yml) for every job board config.yml
    knows, on or off. The European boards are read with `getattr`: their
    configuration arrives with their own branch."""
    out: list[tuple[str, bool]] = []
    for declare in extensions.current().board_declarers:
        out += declare(config)
    section = getattr(config, "francetravail", None)
    if section is not None:
        out.append(("francetravail", bool(section.enabled)))
    rss = getattr(config, "rss", None)
    if rss is not None and rss.feeds:
        out += [(f"rss:{url.split('//')[-1].split('/')[0]}", bool(rss.enabled))
                for url in rss.feeds]
    for key in ("adzuna", "reed", "landingjobs"):
        section = getattr(config, key, None)
        if section is not None:
            out.append((key, bool(section.enabled)))
    return out


# --- what the cycle writes ---------------------------------------------------

def _load(db) -> dict:
    try:
        raw = json.loads(db.get_state(_STATE_KEY, "{}") or "{}")
    except ValueError:
        return {}
    return raw if isinstance(raw, dict) else {}


def save_cycle(db, health: dict, read: list[str], now: datetime) -> None:
    """Keeps the last read of each source, and which ones the cycle read.

    `health` is the cycle's in-memory table: it only knows the sources read
    since the last start, so the persisted rows of the others are kept, and
    a failure keeps the date of the last success.
    """
    previous = _load(db)
    sources = previous.get("sources", {})
    for name, row in health.items():
        before = sources.get(name, {})
        merged = dict(row)
        if not merged.get("last_ok_at"):
            merged["last_ok_at"] = before.get("last_ok_at")
        sources[name] = merged
    db.set_state(_STATE_KEY, json.dumps({
        "cycle_at": now.isoformat(), "read": sorted(read), "sources": sources,
    }))


# --- what the page reads -----------------------------------------------------

def _activity(db, now: datetime) -> dict[tuple[str, str], dict]:
    """Offers per source key: new over 7 days, seen again over 24 hours."""
    week = (now - timedelta(days=7)).isoformat()
    day = (now - timedelta(hours=24)).isoformat()
    with db._conn() as conn:
        rows = conn.execute(
            """SELECT source, COALESCE(board, '') AS board,
                      SUM(first_seen >= ?) AS new_7d,
                      SUM(last_seen >= ?) AS seen_24h,
                      MAX(last_seen) AS last_seen
               FROM jobs GROUP BY source, board""", (week, day)).fetchall()
    out = {}
    for row in rows:
        out[(row["source"], row["board"])] = {
            "new_7d": row["new_7d"] or 0, "seen_24h": row["seen_24h"] or 0,
            "last_seen": row["last_seen"]}
    return out


def _activity_for(name: str, activity: dict) -> dict:
    """The rows of `jobs` a source wrote. Each family names its rows its own
    way: `greenhouse` + `stripe`, `jobspy` + `linkedin`, `wttj` + `wttj`,
    `freework` + `freework:contractor`."""
    family, _, rest = name.partition(":")
    total = {"new_7d": 0, "seen_24h": 0, "last_seen": None}
    for (source, board), values in activity.items():
        if source != family:
            continue
        if not (rest == "" or board == rest or board == name
                or board.casefold() == rest.casefold()):
            continue
        total["new_7d"] += values["new_7d"]
        total["seen_24h"] += values["seen_24h"]
        if values["last_seen"] and (total["last_seen"] is None
                                    or values["last_seen"] > total["last_seen"]):
            total["last_seen"] = values["last_seen"]
    return total


def _parse(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        value = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _row(name: str, *, built: bool, switched_on: bool, status: dict,
         read: set, tracker: SourceHealth, rhythm: SourceRhythm,
         activity: dict, now: datetime) -> dict:
    # A source read for several sites (JobSpy): a site's read is the
    # source's, and a block holds for the site alone.
    run_name = _run_name(name)
    site = name.split(":", 1)[1] if run_name != name else None
    last = status.get(run_name, {})
    entry = tracker.entry(run_name)
    blocked = (last.get("blocked") or {}).get(site) if site else None
    last_ok = _parse(last.get("last_ok_at"))
    interval = rhythm.interval(run_name)

    if not switched_on:
        state = OFF
    elif not built:
        state = UNCONFIGURED
    elif tracker.is_dead(run_name):
        state = DEAD
    elif last and not last.get("ok", True):
        state = FAILING
    elif blocked:
        state = BLOCKED
    elif not last:
        state = UNKNOWN
    elif last_ok is not None and now - last_ok > STALE_AFTER:
        # Neither failing nor read: the board is not asked any more (no
        # account wants it), or not read since long.
        state = IDLE if run_name not in read else STALE
    elif run_name not in read:
        state = IDLE
    elif interval is not None:
        state = SLOWED
    else:
        state = ACTIVE

    return {
        "name": name,
        "label": label(name),
        "state": state,
        "last_ok_at": last.get("last_ok_at"),
        "last_count": last.get("count") if last.get("ok") else None,
        "failures": entry.failures if entry else 0,
        "error": blocked or (last.get("error") if not last.get("ok", True) else None)
                 or (entry.last_error if entry else None),
        "interval_h": int(interval.total_seconds() // 3600) if interval else None,
        **_activity_for(name, activity),
    }


def _sort(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda r: (ORDER.index(r["state"]), r["label"].casefold()))


def snapshot(db, sources, declared: list[tuple[str, bool]],
             now: datetime | None = None) -> dict:
    """The page's payload: the job boards, the career pages, the last cycle."""
    now = now or datetime.now(timezone.utc)
    persisted = _load(db)
    status = persisted.get("sources", {})
    read = set(persisted.get("read", []))
    tracker, rhythm = SourceHealth(db), SourceRhythm(db)
    activity = _activity(db, now)
    built = {source.name for source in sources}
    common = dict(status=status, read=read, tracker=tracker, rhythm=rhythm,
                  activity=activity, now=now)

    board_names = [name for name, _ in declared]
    boards = [_row(name, built=_run_name(name) in built,
                   switched_on=on, **common)
              for name, on in declared]
    # A board built but unknown to `declared_boards` (a new family) is still
    # shown rather than lost.
    boards += [_row(name, built=True, switched_on=True, **common)
               for name in sorted(built)
               if is_board(name) and name not in extensions.current().multi_site_families
               and name not in board_names]

    pages = [_row(name, built=True, switched_on=True, **common)
             for name in sorted(built) if not is_board(name)]
    counts: dict[str, int] = {}
    for row in pages:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    return {
        "cycle_at": persisted.get("cycle_at"),
        "boards": _sort(boards),
        "pages": {
            "total": len(pages),
            "counts": counts,
            # The ones that need a look first, then everything else.
            "rows": _sort(pages),
        },
    }
