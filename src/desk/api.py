"""The board's routes, grafted onto the bot's aiohttp.

No SQL here: everything goes through `Database`, which already knows what
"still open" means. No state either — the `Database` instance travels in
`app[DB]`, so that tests build the application without touching the bot.
Error messages speak the reader's language (`tr`, bound by
`i18n.web.language_middleware`).
"""
import asyncio
import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from aiohttp import web

from src import applications, budget, extensions, reminders, user_prefs
from src.auth.guards import current_user
from src.database import (
    Database,
    OUTREACH_ACTION_RESULTS,
    OUTREACH_ACTION_STATES,
    OUTREACH_ACTION_TYPES,
    OUTREACH_CONTACT_KINDS,
    OUTREACH_LANES,
    OUTREACH_PRIORITIES,
    OUTREACH_SEGMENTS,
    OUTREACH_STATUSES,
    advances,
)
from src.desk.serialise import board_row, job_detail, region_menu
from src.i18n import localise
from src.i18n.web import asset_version, add_routes as add_i18n_routes
from src.i18n.web import page as i18n_page
from src.i18n.web import request_language, tr
from src.notifier import status_label
from src.opportunities import CHANNELS, today
from src.personal_scoring import (UserScores, ensure_scored, explain,
                                   load_scoring_prefs)
from src.prospect_search import (ProspectQuery, ProspectSearchError,
                                 discovery_defaults)

logger = logging.getLogger(__name__)

PREFIX = "/board"
_STATIC = Path(__file__).parent / "static"

# A typed key rather than a string: aiohttp deprecates `app["db"]` and will
# make it an error. `requirements.txt` does not cap the upper version, so an
# image rebuild would be enough to break the board without touching
# anything.
DB = web.AppKey("db", Database)
PROSPECT_SEARCHER = web.AppKey("prospect_searcher", object)

# True when three-stage scoring is on: the board then reads the current
# user's user_job_scores instead of jobs.score.
MULTI_USER_SCORING = web.AppKey("multi_user_scoring", bool)
# `config.finance`, for rating an account that has no score yet.
BOARD_FINANCE = web.AppKey("board_finance", object)

# The scale. Bounds included, and no 0: "I have no opinion" is said by not
# rating.
RATINGS = (1, 2, 3, 4, 5)

# A closed list, so that reasons stay countable. An unknown code is refused:
# a typo on the page side would otherwise produce a ghost category in the
# labels, invisible until the analysis.
#
# The first three were asked for; the next four are those of the old list
# that do not write naturally as a sentence. The others (`junior`,
# `secteur`, `flou`, `duree`, `poste`, and the six reasons for a yes) stay
# readable in the database but are no longer offered: they are history, not
# a living vocabulary. The codes are data: they stay as stored.
REASONS = ("hors_sujet", "poste_mou", "senior", "loin", "esn", "argent", "site")

# Beyond this, it is no longer a justification but a document. The page
# already caps the field; this ceiling is for what does not come through the
# page.
MAX_COMMENT = 2000


def _db(request) -> Database:
    return request.app[DB]


def _job_or_404(request):
    """The offer, or 404 — without requiring it to still be on the board.

    `get_by_id` and not `get_board`: an offer judged from a tab left open
    must be judgeable even if it expired between loading and clicking.
    Restricting it to the board would make the vote fail with 404 just when
    it is worth the most, the one given on an offer one took the time to
    read.

    The gap cannot be exploited from the page, which only knows the board's
    ids, and both routes are behind the same lock.
    """
    job_id = request.match_info["job_id"]
    job = _db(request).get_by_id(job_id)
    if job is None:
        raise web.HTTPNotFound(text=tr("unknown offer"))
    return job


async def jobs_handler(request):
    user = current_user(request)
    db = _db(request)
    if request.app.get(MULTI_USER_SCORING, False):
        finance = request.app.get(BOARD_FINANCE)
        if finance is not None:
            # A new account, or one invited after the switch: rated on the
            # stock at its first visit rather than shown an empty board.
            await asyncio.to_thread(ensure_scored, db, user.id, finance)
        # Their score, their order, their exclusions: that is the whole
        # point of batch 4.
        rows = UserScores(db).board(user.id)
    else:
        rows = db.get_board(user_id=user.id)
    zones = _reader_zones(db, user.id)
    board = [board_row(job, verdict, status, zones)
             for job, verdict, status in rows]
    return web.json_response({
        "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "count": len(rows),
        # A separate list rather than a field per row: it is a state of the
        # follow-up, not a property of the offer, and adding it to
        # `board_row` would cost a join and one more value in a tuple that
        # three callers unpack by position.
        "pending_mail": db.get_pending_mail_ids(user_id=user.id),
        # The offers this reader means to apply to: what the Workbench
        # shows, apart from the rating (2026-12-04).
        "shortlist": db.get_shortlist_ids(user_id=user.id),
        # Same reasoning: the reminder date belongs to the application.
        "follow_ups": db.get_follow_ups(user_id=user.id),
        # The interview rounds of each application in talks (`src/rounds.py`).
        "rounds": db.get_rounds_map(user_id=user.id),
        # Where else each offer was published, and its last repost: the
        # same opening is rated once, on one card.
        "seen_elsewhere": db.seen_elsewhere(row["id"] for row in board),
        # Its rank (first at J+7, second at J+14) and whether it is due.
        "reminders": reminders.reminders(db, user.id, today()),
        # The interviews still ahead (from this morning on), for the strip
        # above the list and its calendar link.
        "interviews": [
            {"job_id": i["job_id"], "at": i["interview_at"]}
            for i in db.get_interviews(user_id=user.id, since=(
                datetime.now(timezone.utc) - timedelta(hours=12)).isoformat())],
        # An account that never saved its expectations is scored against the
        # defaults: the board says so with a card, rather than letting the
        # order look personal when it is not.
        "preferences_saved": user_prefs.saved_at(db, user.id) is not None,
        # The Region filter's options, drawn from the reader's zones and
        # from what the list holds: each account its own geography.
        "regions": region_menu([row["region"] for row in board], zones,
                               request_language(request)),
        "jobs": board,
    })


# Saved views of the board: a name and the query string of a filtered list
# ("f=up&sort=fresh"). Kept per account in `state`, so that a view saved on
# the laptop is there on the phone.
MAX_VIEWS = 12
MAX_VIEW_NAME = 40
MAX_VIEW_QUERY = 400


def _views_key(user_id: int) -> str:
    return f"board_views:{user_id}"


def _read_views(db, user_id: int) -> list[dict]:
    try:
        views = json.loads(db.get_state(_views_key(user_id), "[]"))
    except ValueError:
        return []
    return views if isinstance(views, list) else []


async def views_handler(request):
    user = current_user(request)
    return web.json_response({"views": _read_views(_db(request), user.id)})


async def save_views_handler(request):
    """The whole list, replaced: the page holds it and sends it back after
    each addition or removal, a list of twelve at most."""
    body = await _json_body(request)
    views = body.get("views")
    if not isinstance(views, list):
        raise web.HTTPBadRequest(text=tr("views: list expected"))
    if len(views) > MAX_VIEWS:
        raise web.HTTPBadRequest(text=tr("{max} saved views at most.",
                                         max=MAX_VIEWS))
    clean = []
    for view in views:
        if not isinstance(view, dict):
            raise web.HTTPBadRequest(text=tr("views: list expected"))
        name, query = view.get("name"), view.get("query")
        if not isinstance(name, str) or not name.strip() or len(name) > MAX_VIEW_NAME:
            raise web.HTTPBadRequest(text=tr(
                "A view needs a name of {max} characters at most.",
                max=MAX_VIEW_NAME))
        if not isinstance(query, str) or len(query) > MAX_VIEW_QUERY:
            raise web.HTTPBadRequest(text=tr("views: list expected"))
        clean.append({"name": name.strip(), "query": query.lstrip("?")})
    user = current_user(request)
    _db(request).set_state(_views_key(user.id), json.dumps(clean))
    return web.json_response({"views": clean})


async def search_handler(request):
    """The ids of the offers whose summary or technologies hold `q`: the
    half of the board's search the page cannot do on its own rows."""
    text = (request.query.get("q") or "").strip()
    if len(text) < 2:
        return web.json_response({"q": text, "ids": []})
    if len(text) > 100:
        raise web.HTTPBadRequest(text=tr("search: 100 characters at most"))
    user = current_user(request)
    ids = _db(request).search_job_ids(text, user_id=user.id)
    return web.json_response({"q": text, "ids": ids})


def _reader_zones(db, user_id: int) -> list[dict]:
    """The reader's zones, or none if their expectations no longer read: the
    board must still open, with countries instead of zones."""
    try:
        return user_prefs.load(db, user_id).zones
    except user_prefs.PreferencesError:
        logger.warning("board: unreadable expectations for user %s", user_id)
        return []


def _personal_detail(request, job):
    """The offer as the reader sees it, and the receipt of their score.

    With multi-user scoring the board rows carry the reader's score; the
    panel must carry the same reading: their refined risks and missing
    skills (stage 3 writes them in `user_job_scores.axes`), not the neutral
    annotation every account shares (audit bug 6). Without a row for this
    reader, the shared offer, with no receipt.
    """
    if not request.app.get(MULTI_USER_SCORING, False):
        return job, None
    user_id = current_user(request).id
    found = UserScores(_db(request)).one(user_id, job.id)
    if found is None:
        return job, None
    personal, info = found
    finance = request.app.get(BOARD_FINANCE)
    if finance is None or info["excluded"]:
        return personal, None
    try:
        sp = load_scoring_prefs(_db(request), user_id)
    except ValueError:
        # Expectations that no longer validate: the page says so elsewhere;
        # the panel still shows the offer.
        logger.warning("user %s: expectations unreadable, no receipt", user_id)
        return personal, None
    receipt = explain(personal, sp, finance, info["axes"])
    receipt["stored"] = info["score"]
    receipt["refined"] = info["refined"]
    return personal, receipt


async def job_handler(request):
    job, receipt = await asyncio.to_thread(
        _personal_detail, request, _job_or_404(request))
    detail = job_detail(job, request_language(request))
    detail["why"] = receipt
    return web.json_response(detail)


# Every status the board can set. "prepared" included: it is where a
# correction lands ("I did not send it after all").
CLICKABLE_STATUSES = Database.APPLICATION_STATUSES


async def _json_body(request) -> dict:
    try:
        body = await request.json()
    except Exception:
        raise web.HTTPBadRequest(text=tr("unreadable body: JSON expected"))
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text=tr("JSON object expected"))
    return body


async def verdict_handler(request):
    job = _job_or_404(request)
    body = await _json_body(request)

    rating = body.get("rating")
    # `isinstance(rating, bool)` first: in Python True == 1, so a boolean
    # would pass the membership test and be written as a rating.
    if isinstance(rating, bool) or rating not in RATINGS:
        raise web.HTTPBadRequest(text=tr("unknown rating: {value}",
                                         value=repr(rating)))

    reasons = body.get("reasons")
    if reasons is not None:
        if not isinstance(reasons, list):
            raise web.HTTPBadRequest(text=tr("reasons: list expected"))
        if reasons and rating >= 4:
            raise web.HTTPBadRequest(
                text=tr("a high rating carries no reason"))
        unknown = [r for r in reasons if r not in REASONS]
        if unknown:
            raise web.HTTPBadRequest(text=tr("unknown reasons: {values}",
                                             values=unknown))

    comment = body.get("comment")
    if comment is not None:
        if not isinstance(comment, str):
            raise web.HTTPBadRequest(text=tr("comment: text expected"))
        if len(comment) > MAX_COMMENT:
            raise web.HTTPBadRequest(text=tr(
                "comment too long: {length} characters, {max} at most",
                length=len(comment), max=MAX_COMMENT))
        comment = comment.strip()

    _db(request).record_rating(job.id, rating, reasons=reasons,
                               comment=comment, user_id=current_user(request).id)
    logger.info("board: %s rated %s on %s", job.company, rating, job.id)
    return web.json_response({
        "rating": rating,
        "reasons": reasons or [],
        "comment": comment or "",
    })


async def clear_verdict_handler(request):
    job = _job_or_404(request)
    _db(request).clear_feedback(job.id, user_id=current_user(request).id)
    # Logged like the rating: these lines are the board's only log, and a
    # verdict taken back is as much a decision as a verdict given.
    logger.info("board: verdict removed on %s", job.id)
    return web.Response(status=204)


def _own_job_or_404(request, job_id: Optional[str] = None):
    """`_job_or_404`, refusing an offer someone else added by hand: closing
    or merging it would act on a lead that is not the reader's."""
    db = _db(request)
    job_id = job_id or request.match_info["job_id"]
    job = db.get_by_id(job_id)
    owner = db.added_by(job_id) if job is not None else None
    if job is None or owner not in (None, current_user(request).id):
        raise web.HTTPNotFound(text=tr("unknown offer"))
    return job


async def shortlist_handler(request):
    """POST puts the offer on the "to apply" list, DELETE takes it off."""
    job = _own_job_or_404(request)
    on = request.method == "POST"
    _db(request).set_shortlisted(job.id, on, user_id=current_user(request).id)
    logger.info("board: %s %s the shortlist", job.id,
                "joins" if on else "leaves")
    return web.json_response({"shortlisted": on})


async def closed_handler(request):
    """POST marks the offer closed for everyone, DELETE reopens it."""
    job = _own_job_or_404(request)
    closed = request.method == "POST"
    _db(request).set_closed(job.id, closed, user_id=current_user(request).id)
    logger.info("board: %s marked %s", job.id, "closed" if closed else "open")
    return web.json_response({"closed": closed})


async def duplicate_handler(request):
    """Two offers are one: `{"of": "<other id>"}`. Keeps one, hides the
    other; says which, so that the page can follow."""
    job = _own_job_or_404(request)
    body = await _json_body(request)
    other_id = body.get("of")
    if not isinstance(other_id, str) or not other_id:
        raise web.HTTPBadRequest(text=tr("“of”: the other offer's id expected"))
    other = _own_job_or_404(request, other_id)
    try:
        kept, hidden = _db(request).report_duplicate(
            job.id, other.id, user_id=current_user(request).id)
    except ValueError:
        raise web.HTTPConflict(text=tr(
            "Both offers carry an application: neither can be hidden."))
    logger.info("board: %s reported as a duplicate of %s", hidden, kept)
    return web.json_response({"kept": kept, "hidden": hidden})


async def undo_duplicate_handler(request):
    job_id = request.match_info["job_id"]
    twin = _db(request).undo_duplicate(job_id)
    if twin is None:
        raise web.HTTPNotFound(text=tr("this offer was not reported as a duplicate"))
    logger.info("board: %s no longer a duplicate of %s", job_id, twin)
    return web.json_response({"restored": job_id, "twin": twin})


def _label(status, request) -> str:
    return status_label(status, request_language(request))


async def status_handler(request):
    """Moves an application. Forward by default; backward only on purpose.

    Without `force`, the email tracking's rule holds: a status never moves
    back, except to an exit (refused, withdrawn). An email may have moved the
    application forward since the page was loaded, and a stale click must not
    undo it — hence the 409, which says where it stands.

    `force: true` is a correction made by hand ("I did not send it", "the
    interview was cancelled"): written as asked, and logged as any move.
    """
    job = _job_or_404(request)
    body = await _json_body(request)

    status = body.get("status")
    if status not in CLICKABLE_STATUSES:
        raise web.HTTPBadRequest(text=tr("unknown status: {value}",
                                         value=repr(status)))
    force = body.get("force") is True

    db = _db(request)
    user_id = current_user(request).id
    current = db.get_application_status(job.id, user_id=user_id)
    if current == status:
        if body.get("channel") in CHANNELS:
            db.set_application_channel(job.id, body["channel"], user_id=user_id)
        return web.json_response({"status": current})
    if not force and not advances(current, status):
        logger.info("board: %s already at %s, \"%s\" refused",
                    job.id, current, status)
        return web.json_response(
            {"status": current,
             "error": tr("already further than “{target}”: {status}",
                         target=_label(status, request),
                         status=_label(current, request))},
            status=409)

    channel = body.get("channel")
    if channel is not None and channel not in CHANNELS:
        raise web.HTTPBadRequest(text=tr("unknown channel: {value}",
                                         value=repr(channel)))
    db.set_application_status(job.id, status, user_id=user_id, source="web")
    if status == "sent":
        # The file as it went: kept for the day a recruiter calls back.
        from src.desk.application_api import LETTERS_DIR
        applications.snapshot_sent(db, user_id, job.id,
                                   letters_dir=request.app.get(LETTERS_DIR, "data/letters"),
                                   day=datetime.now(timezone.utc).date().isoformat())
    if channel is not None:
        db.set_application_channel(job.id, channel, user_id=user_id)
    logger.info("board: %s moves to %s%s", job.id, status,
                " (correction)" if force else "")
    return web.json_response({"status": status})


async def rounds_handler(request):
    """The application's interview rounds, written whole:
    `{"rounds": [{"kind", "label", "at", "done"}, ...]}`."""
    from src import rounds as rounds_mod
    job = _job_or_404(request)
    body = await _json_body(request)
    try:
        cleaned = rounds_mod.normalise(body.get("rounds"))
    except ValueError as e:
        raise web.HTTPBadRequest(text=str(e)) from None
    db = _db(request)
    user_id = current_user(request).id
    if not db.set_rounds(job.id, cleaned, user_id=user_id):
        raise web.HTTPNotFound(text=tr("no application for this offer"))
    return web.json_response({"rounds": cleaned,
                              "interview_at": rounds_mod.next_interview(cleaned)})


# --- prospecting -------------------------------------------------------------


def _required_text(body: dict, field: str) -> str:
    value = body.get(field)
    if not isinstance(value, str) or not value.strip():
        raise web.HTTPBadRequest(text=tr("{field}: non-empty text expected",
                                         field=field))
    return value.strip()


def _optional_text(body: dict, field: str) -> str | None:
    value = body.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise web.HTTPBadRequest(text=tr("{field}: text expected", field=field))
    return value.strip() or None


def _choice(value, allowed: tuple[str, ...], field: str) -> str:
    if value not in allowed:
        raise web.HTTPBadRequest(text=tr("unknown {field}: {value}",
                                         field=field, value=repr(value)))
    return value


def _optional_iso(body: dict, field: str) -> str | None:
    value = _optional_text(body, field)
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise web.HTTPBadRequest(text=tr("{field}: ISO 8601 date expected",
                                         field=field))
    if parsed.tzinfo is None:
        raise web.HTTPBadRequest(text=tr("{field}: time zone required",
                                         field=field))
    return parsed.isoformat(timespec="seconds")


def _optional_url(body: dict, field: str) -> str | None:
    value = _optional_text(body, field)
    if value is None:
        return None
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise web.HTTPBadRequest(text=tr("{field}: http(s) URL expected",
                                         field=field))
    return value


def _integer_id(value, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise web.HTTPBadRequest(text=tr("{field}: integer expected",
                                         field=field))
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(text=tr("{field}: integer expected",
                                         field=field))
    if parsed <= 0:
        raise web.HTTPBadRequest(text=tr("{field}: positive integer expected",
                                         field=field))
    return parsed


def _account_id(request) -> int:
    return _integer_id(request.match_info["account_id"], "account_id")


def _account_or_404(request, *, include_related=True) -> dict:
    account = _db(request).get_outreach_account(
        _account_id(request), user_id=current_user(request).id,
        include_related=include_related)
    if account is None:
        raise web.HTTPNotFound(text=tr("unknown prospecting account"))
    return account


async def outreach_accounts_handler(request):
    filters = {}
    vocabularies = {
        "lane": OUTREACH_LANES,
        "segment": OUTREACH_SEGMENTS,
        "priority": OUTREACH_PRIORITIES,
        "status": OUTREACH_STATUSES,
    }
    for field, allowed in vocabularies.items():
        value = request.query.get(field)
        if value is not None:
            filters[field] = _choice(value, allowed, field)
    if request.query.get("city"):
        filters["city"] = request.query["city"]
    accounts = _db(request).list_outreach_accounts(
        user_id=current_user(request).id, **filters)
    return web.json_response({
        "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "count": len(accounts),
        "accounts": accounts,
    })


def _bounded_text(body: dict, field: str, maximum: int, *, required=False):
    value = _required_text(body, field) if required else _optional_text(body, field)
    if value is not None and len(value) > maximum:
        raise web.HTTPBadRequest(text=tr("{field}: {max} characters at most",
                                         field=field, max=maximum))
    return value


async def discover_outreach_handler(request):
    """Preview sourced web candidates without writing to the pipeline."""
    searcher = request.app.get(PROSPECT_SEARCHER)
    if searcher is None:
        raise web.HTTPServiceUnavailable(text=tr("web search not configured"))
    body = await _json_body(request)
    allowed = {"lane", "segment", "locations", "keywords", "limit"}
    unknown = set(body) - allowed
    if unknown:
        raise web.HTTPBadRequest(text=tr("unknown fields: {fields}",
                                         fields=sorted(unknown)))
    limit = body.get("limit", 6)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
        raise web.HTTPBadRequest(
            text=tr("limit: integer between 1 and 10 expected"))
    query = ProspectQuery(
        lane=_choice(body.get("lane"), OUTREACH_LANES, "lane"),
        segment=_choice(body.get("segment"), OUTREACH_SEGMENTS, "segment"),
        locations=_bounded_text(body, "locations", 400, required=True),
        keywords=_bounded_text(body, "keywords", 400) or "",
        limit=limit,
        language=request_language(request),
    )
    user = current_user(request)
    refused = budget.refusal(_db(request), user, "prospect")
    if refused == budget.BUDGET:
        raise web.HTTPPaymentRequired(text=tr(
            "This month's LLM budget is used up: the web search is paused "
            "until the 1st."))
    if refused == budget.RATE:
        raise web.HTTPTooManyRequests(text=tr(
            "Too many web searches in the last hour: try again later."))
    try:
        candidates = await searcher.search(query, user_id=user.id)
    except ProspectSearchError as exc:
        raise web.HTTPBadGateway(text=localise(request_language(request), exc))

    existing = {
        (item["name"].strip().casefold(), (item["city"] or "").strip().casefold()):
        item["id"]
        for item in _db(request).list_outreach_accounts(
            user_id=current_user(request).id)
    }
    for candidate in candidates:
        key = (
            candidate["name"].strip().casefold(),
            (candidate.get("city") or "").strip().casefold(),
        )
        candidate["existing_account_id"] = existing.get(key)
    return web.json_response({
        "searched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "count": len(candidates),
        "candidates": candidates,
    })


async def discovery_defaults_handler(request):
    """The "Find prospects" form's first values, from the reader's own
    expectations (and no longer "Angers and Rennes" for everyone)."""
    user = current_user(request)
    try:
        prefs = user_prefs.load(_db(request), user.id)
    except user_prefs.PreferencesError:
        prefs = user_prefs.UserPreferences()
    return web.json_response(discovery_defaults(prefs, request_language(request)))


async def create_outreach_account_handler(request):
    body = await _json_body(request)
    status = body.get("status", "a_rechercher")
    payload = {
        "name": _required_text(body, "name"),
        "city": _optional_text(body, "city"),
        "lane": _choice(body.get("lane"), OUTREACH_LANES, "lane"),
        "segment": _choice(body.get("segment"), OUTREACH_SEGMENTS, "segment"),
        "tier": _optional_text(body, "tier"),
        "priority": _choice(
            body.get("priority"), OUTREACH_PRIORITIES, "priority"),
        "status": _choice(status, OUTREACH_STATUSES, "status"),
        "reason": _optional_text(body, "reason"),
        "source_url": _optional_url(body, "source_url"),
        "verified_at": _optional_iso(body, "verified_at"),
    }
    if payload["status"] in ("contacte", "reponse", "echange", "opportunite"):
        raise web.HTTPBadRequest(
            text=tr("a next action is required before this status"))
    try:
        account = _db(request).create_outreach_account(
            user_id=current_user(request).id, **payload)
    except sqlite3.IntegrityError as exc:
        # `user_id` is also a foreign key since Task 10: an FK violation
        # raises the same exception as a duplicate. Only conclude it is a
        # duplicate if the identity index is really what spoke.
        if "UNIQUE" not in str(exc):
            raise
        raise web.HTTPConflict(
            text=tr("this account already exists in this city"))
    return web.json_response(account, status=201)


async def outreach_account_handler(request):
    return web.json_response(_account_or_404(request))


async def update_outreach_account_handler(request):
    _account_or_404(request, include_related=False)
    body = await _json_body(request)
    changes = {}
    parsers = {
        "name": lambda: _required_text(body, "name"),
        "city": lambda: _optional_text(body, "city"),
        "lane": lambda: _choice(body["lane"], OUTREACH_LANES, "lane"),
        "segment": lambda: _choice(
            body["segment"], OUTREACH_SEGMENTS, "segment"),
        "tier": lambda: _optional_text(body, "tier"),
        "priority": lambda: _choice(
            body["priority"], OUTREACH_PRIORITIES, "priority"),
        "status": lambda: _choice(
            body["status"], OUTREACH_STATUSES, "status"),
        "reason": lambda: _optional_text(body, "reason"),
        "source_url": lambda: _optional_url(body, "source_url"),
        "verified_at": lambda: _optional_iso(body, "verified_at"),
    }
    unknown = set(body) - set(parsers)
    if unknown:
        raise web.HTTPBadRequest(text=tr("unknown fields: {fields}",
                                         fields=sorted(unknown)))
    for field in body:
        changes[field] = parsers[field]()
    try:
        account = _db(request).update_outreach_account(
            _account_id(request), user_id=current_user(request).id, **changes)
    except sqlite3.IntegrityError:
        raise web.HTTPConflict(
            text=tr("this account already exists in this city"))
    except ValueError as exc:
        raise web.HTTPBadRequest(text=localise(request_language(request), exc))
    return web.json_response(account)


async def create_outreach_contact_handler(request):
    account = _account_or_404(request, include_related=False)
    body = await _json_body(request)
    public_email = _optional_text(body, "public_email")
    source_url = _optional_url(body, "source_url")
    if public_email and not source_url:
        raise web.HTTPBadRequest(
            text=tr("source_url is required for a public email address"))
    payload = {
        "account_id": account["id"],
        "full_name": _required_text(body, "full_name"),
        "role": _optional_text(body, "role"),
        "contact_kind": _choice(
            body.get("contact_kind"), OUTREACH_CONTACT_KINDS, "contact_kind"),
        "linkedin_url": _optional_url(body, "linkedin_url"),
        "public_email": public_email,
        "source_url": source_url,
        "intro_via": _optional_text(body, "intro_via"),
        "verified_at": _optional_iso(body, "verified_at"),
        "notes": _optional_text(body, "notes"),
    }
    try:
        contact = _db(request).create_outreach_contact(
            user_id=current_user(request).id, **payload)
    except LookupError as exc:
        # Redundant with `_account_or_404` above as long as it precedes this
        # call, but `Database`'s guard must stay translated for itself:
        # without this net, a call that one day omitted it would return
        # 500 + traceback instead of the 404 the contract promises.
        raise web.HTTPNotFound(text=localise(request_language(request), exc))
    except sqlite3.IntegrityError as exc:
        if "UNIQUE" not in str(exc):
            raise
        raise web.HTTPConflict(
            text=tr("this LinkedIn profile is already saved for this account"))
    return web.json_response(contact, status=201)


def _action_payload(body: dict, *, partial: bool = False) -> dict:
    payload = {}
    if not partial or "action_type" in body:
        payload["action_type"] = _choice(
            body.get("action_type"), OUTREACH_ACTION_TYPES, "action_type")
    if not partial or "state" in body:
        payload["state"] = _choice(
            body.get("state"), OUTREACH_ACTION_STATES, "state")
    if not partial or "due_at" in body:
        payload["due_at"] = _optional_iso(body, "due_at")
    if not partial or "occurred_at" in body:
        payload["occurred_at"] = _optional_iso(body, "occurred_at")
    for field in ("draft", "note"):
        if not partial or field in body:
            payload[field] = _optional_text(body, field)
    if not partial or "result" in body:
        result = _optional_text(body, "result")
        payload["result"] = (
            _choice(result, OUTREACH_ACTION_RESULTS, "result")
            if result is not None else None
        )
    state = payload.get("state", body.get("state"))
    # On PATCH, the due date may already live on the row. Persistence
    # validates the merged state; here `due_at` can only be required on
    # creation, when there is nothing to keep yet.
    if not partial and state == "planned" and not payload.get("due_at"):
        raise web.HTTPBadRequest(text=tr("a planned action needs a due date"))
    if state == "done" and not payload.get("occurred_at"):
        payload["occurred_at"] = datetime.now(timezone.utc).isoformat(
            timespec="seconds")
    return payload


async def create_outreach_action_handler(request):
    account = _account_or_404(request, include_related=False)
    body = await _json_body(request)
    payload = _action_payload(body)
    payload.update({
        "account_id": account["id"],
        "contact_id": _integer_id(body.get("contact_id"), "contact_id"),
        "job_id": _optional_text(body, "job_id"),
        "prospect_urn": _optional_text(body, "prospect_urn"),
    })
    try:
        action = _db(request).create_outreach_action(
            user_id=current_user(request).id, **payload)
    except LookupError as exc:
        # The same deliberate redundancy as above, for the same reason.
        raise web.HTTPNotFound(text=localise(request_language(request), exc))
    except (sqlite3.IntegrityError, ValueError) as exc:
        raise web.HTTPBadRequest(text=localise(request_language(request), exc))
    return web.json_response(action, status=201)


async def update_outreach_action_handler(request):
    action_id = _integer_id(request.match_info["action_id"], "action_id")
    user_id = current_user(request).id
    if _db(request).get_outreach_action(action_id, user_id=user_id) is None:
        raise web.HTTPNotFound(text=tr("unknown prospecting action"))
    body = await _json_body(request)
    allowed = {"state", "due_at", "occurred_at", "draft", "note", "result"}
    unknown = set(body) - allowed
    if unknown:
        raise web.HTTPBadRequest(text=tr("unknown fields: {fields}",
                                         fields=sorted(unknown)))
    try:
        action = _db(request).update_outreach_action(
            action_id, user_id=user_id, **_action_payload(body, partial=True))
    except ValueError as exc:
        raise web.HTTPBadRequest(text=localise(request_language(request), exc))
    return web.json_response(action)


async def company_handler(request):
    """The company page's content: `?name=Decathlon`. The sheet is the Pro
    `company_sheet` service; without it the page has nothing to show."""
    company_sheet = extensions.current().service("company_sheet")
    if company_sheet is None:
        return web.json_response(
            {"error": tr("Company pages are not available on this server.")},
            status=503)
    name = (request.query.get("name") or "").strip()
    if not name or len(name) > 200:
        raise web.HTTPBadRequest(text=tr("company name expected"))
    user = current_user(request)
    db = _db(request)

    def build():
        scores = None
        if request.app.get(MULTI_USER_SCORING, False):
            scores = {job_id: row["score"]
                      for job_id, row in UserScores(db).rows(user.id).items()}
        return company_sheet.sheet(db, user.id, name, scores=scores)

    found = await asyncio.to_thread(build)
    if found is None:
        raise web.HTTPNotFound(text=tr("no offer nor prospecting account for "
                                       "this company"))
    return web.json_response(found)


async def company_page_handler(request):
    return i18n_page(request, _STATIC / "company.html")


async def page_handler(request):
    return i18n_page(request, _STATIC / "board.html")


async def script_handler(request):
    # Type set by hand: `mimetypes` reads the Windows registry, which
    # sometimes returns text/plain for .js. The browser then refuses to run
    # the script, and nothing on the server side looks broken.
    return web.FileResponse(
        _STATIC / "board.js",
        headers={"Content-Type": "application/javascript; charset=utf-8"},
    )


async def dashboard_style_handler(request):
    """Serves the stylesheet shared by the board's new spaces."""
    return web.FileResponse(
        _STATIC / "dashboard.css",
        headers={"Content-Type": "text/css; charset=utf-8"},
    )


async def outreach_page_handler(request):
    return i18n_page(request, _STATIC / "prospection.html")


async def outreach_script_handler(request):
    return web.FileResponse(
        _STATIC / "prospection.js",
        headers={"Content-Type": "application/javascript; charset=utf-8"},
    )


_THEME_ASSETS = {
    "design-system.css": "text/css; charset=utf-8",
    "board.css": "text/css; charset=utf-8",
    "prospection.css": "text/css; charset=utf-8",
    "opportunities.css": "text/css; charset=utf-8",
    "company.css": "text/css; charset=utf-8",
    "company.js": "application/javascript; charset=utf-8",
    "shell.js": "application/javascript; charset=utf-8",
    "start.js": "application/javascript; charset=utf-8",
    "start.css": "text/css; charset=utf-8",
    "InterVariable.woff2": "font/woff2",
    "SpaceGrotesk.woff2": "font/woff2",
    "JetBrainsMono.woff2": "font/woff2",
    # The app icons (UX phase 4), public: the browser fetches them for the
    # manifest without the session cookie.
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
    "icon-maskable-512.png": "image/png",
    "apple-touch-icon.png": "image/png",
    "favicon-32.png": "image/png",
}


async def theme_asset_handler(request):
    asset = request.match_info["asset"]
    if asset not in _THEME_ASSETS:
        raise web.HTTPNotFound()
    return web.FileResponse(
        _STATIC / asset, headers={"Content-Type": _THEME_ASSETS[asset]},
    )


def manifest_body(language: str) -> dict:
    """The web app manifest, in the request's language (`tr`).

    `scope` is `/board` without the slash: the offers live at `/board`, and
    a `/board/` scope would leave them outside the app's window.
    """
    return {
        "name": "Tamis Jobs",
        "short_name": "Tamis Jobs",
        "description": tr("Job offers scored for you, rated in one gesture."),
        "lang": language,
        "start_url": "/board?source=app",
        "scope": "/board",
        "id": "/board/",
        "display": "standalone",
        "background_color": "#f7f5f0",
        "theme_color": "#f7f5f0",
        "icons": [
            {"src": "/board/icon-192.png?v=" + asset_version(), "sizes": "192x192", "type": "image/png"},
            {"src": "/board/icon-512.png?v=" + asset_version(), "sizes": "512x512", "type": "image/png"},
            {"src": "/board/icon-maskable-512.png?v=" + asset_version(), "sizes": "512x512",
             "type": "image/png", "purpose": "maskable"},
        ],
        "shortcuts": [
            {"name": tr("Offers to rate"), "url": "/board?f=todo",
             "icons": [{"src": "/board/icon-192.png?v=" + asset_version(), "sizes": "192x192"}]},
            {"name": tr("My workbench"), "url": "/board?mode=etabli",
             "icons": [{"src": "/board/icon-192.png?v=" + asset_version(), "sizes": "192x192"}]},
            {"name": tr("Opportunities"), "url": "/board/opportunities",
             "icons": [{"src": "/board/icon-192.png?v=" + asset_version(), "sizes": "192x192"}]},
        ],
    }


async def manifest_handler(request):
    return web.Response(
        text=json.dumps(manifest_body(request_language(request)), ensure_ascii=False),
        content_type="application/manifest+json", charset="utf-8",
        headers={"Cache-Control": "no-cache",
                 "Vary": "Cookie, Accept-Language"})


async def worker_handler(request):
    # `no-cache` by hand: a worker kept by the HTTP cache would outlive a
    # fix for a day.
    return web.FileResponse(
        _STATIC / "sw.js",
        headers={"Content-Type": "application/javascript; charset=utf-8",
                 "Cache-Control": "no-cache",
                 # The worker sits in /board/ but must also control /board
                 # itself, the offers page.
                 "Service-Worker-Allowed": "/board"},
    )


async def offline_handler(request):
    return i18n_page(request, _STATIC / "offline.html")


async def revalidate_files(request, response):
    """`Cache-Control: no-cache` on every static file of the application.

    Pages and `i18n.js` already carry it; scripts and stylesheets carried no
    directive, and the browser kept them by heuristic. After a deployment, it
    ran the previous `preferences.js` against the new page: a removed node,
    a TypeError before the first fetch, and "My expectations" loaded
    forever. Revalidating costs a 304 through ETag/Last-Modified as long as
    the file has not changed.
    """
    if not isinstance(response, web.FileResponse):
        return
    if request.query.get("v") or request.path.endswith(".woff2"):
        # A versioned URL (`i18n.web.asset_version`) never changes content:
        # a new deploy gives a new URL. Fonts do not change at all.
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        response.headers.setdefault("Cache-Control", "no-cache")


def add_routes(app: web.Application, db: Database, prospect_searcher=None, *,
               profile=None, cities=(), finance=None, collect=None,
               multi_user_scoring: bool = False, llm=None,
               letters_dir: str = "data/letters", search=None,
               gmail_app=None, imap_cipher=None, microsoft_app=None,
               public_origin: str | None = None) -> None:
    """Grafts the board onto an existing application.

    Pages, scripts and stylesheets are served by explicit routes and a
    closed list, without exposing the static directory.

    `multi_user_scoring` switches `jobs_handler` to `UserScores.board`:
    everyone then sees their own score, their own order and their own
    exclusions instead of `jobs.score`, shared by all.
    """
    app[DB] = db
    app[MULTI_USER_SCORING] = multi_user_scoring
    if finance is not None:
        app[BOARD_FINANCE] = finance
    # Application-wide: it also covers the sign-in pages' files, grafted on
    # the same application by `main()`.
    if revalidate_files not in app.on_response_prepare:
        app.on_response_prepare.append(revalidate_files)
    from src.desk.opportunity_api import add_routes as add_opportunities
    add_opportunities(app, db, profile)
    from src.desk.application_api import add_routes as add_application
    add_application(app, llm=llm, letters_dir=letters_dir)
    from src.desk.manual_api import add_routes as add_manual
    add_manual(app, search=search)
    # Before `{asset}` below, which would take /board/account for a file.
    from src.desk.account_api import add_routes as add_account
    add_account(app, gmail_app=gmail_app, imap_cipher=imap_cipher,
                microsoft_app=microsoft_app, public_origin=public_origin)
    # Local import, like the opportunities: `preferences_api` imports `DB`
    # from this module.
    from src.desk.preferences_api import add_routes as add_preferences
    add_preferences(app, db, cities=cities, finance=finance, collect=collect)
    if prospect_searcher is not None:
        app[PROSPECT_SEARCHER] = prospect_searcher
    # Before `{asset}`, which would otherwise swallow /board/i18n.js.
    add_i18n_routes(app)
    app.router.add_get(PREFIX, page_handler)
    # aiohttp does not normalise the trailing slash: without this second
    # route, a bookmark on /board/ returns 404 and the page simply looks
    # missing.
    app.router.add_get(f"{PREFIX}/", page_handler)
    app.router.add_get(f"{PREFIX}/board.js", script_handler)
    app.router.add_get(f"{PREFIX}/dashboard.css", dashboard_style_handler)
    app.router.add_get(f"{PREFIX}/prospection", outreach_page_handler)
    app.router.add_get(f"{PREFIX}/prospection/", outreach_page_handler)
    app.router.add_get(f"{PREFIX}/prospection.js", outreach_script_handler)
    app.router.add_get(f"{PREFIX}/company", company_page_handler)
    app.router.add_get(f"{PREFIX}/manifest.webmanifest", manifest_handler)
    app.router.add_get(f"{PREFIX}/sw.js", worker_handler)
    app.router.add_get(f"{PREFIX}/offline", offline_handler)
    app.router.add_get(f"{PREFIX}/{{asset}}", theme_asset_handler)
    app.router.add_get(f"{PREFIX}/api/jobs", jobs_handler)
    app.router.add_get(f"{PREFIX}/api/search", search_handler)
    app.router.add_get(f"{PREFIX}/api/views", views_handler)
    app.router.add_get(f"{PREFIX}/api/company", company_handler)
    app.router.add_put(f"{PREFIX}/api/views", save_views_handler)
    app.router.add_get(f"{PREFIX}/api/jobs/{{job_id}}", job_handler)
    app.router.add_post(f"{PREFIX}/api/jobs/{{job_id}}/verdict",
                        verdict_handler)
    app.router.add_delete(f"{PREFIX}/api/jobs/{{job_id}}/verdict",
                          clear_verdict_handler)
    app.router.add_post(f"{PREFIX}/api/jobs/{{job_id}}/status", status_handler)
    app.router.add_post(f"{PREFIX}/api/jobs/{{job_id}}/rounds", rounds_handler)
    for method in (app.router.add_post, app.router.add_delete):
        method(f"{PREFIX}/api/jobs/{{job_id}}/shortlist", shortlist_handler)
        method(f"{PREFIX}/api/jobs/{{job_id}}/closed", closed_handler)
    app.router.add_post(f"{PREFIX}/api/jobs/{{job_id}}/duplicate",
                        duplicate_handler)
    app.router.add_delete(f"{PREFIX}/api/jobs/{{job_id}}/duplicate",
                          undo_duplicate_handler)
    app.router.add_get(f"{PREFIX}/api/outreach/accounts",
                       outreach_accounts_handler)
    app.router.add_get(f"{PREFIX}/api/outreach/discover/defaults",
                       discovery_defaults_handler)
    app.router.add_post(f"{PREFIX}/api/outreach/discover",
                        discover_outreach_handler)
    app.router.add_post(f"{PREFIX}/api/outreach/accounts",
                        create_outreach_account_handler)
    app.router.add_get(f"{PREFIX}/api/outreach/accounts/{{account_id}}",
                       outreach_account_handler)
    app.router.add_patch(f"{PREFIX}/api/outreach/accounts/{{account_id}}",
                         update_outreach_account_handler)
    app.router.add_post(
        f"{PREFIX}/api/outreach/accounts/{{account_id}}/contacts",
        create_outreach_contact_handler,
    )
    app.router.add_post(
        f"{PREFIX}/api/outreach/accounts/{{account_id}}/actions",
        create_outreach_action_handler,
    )
    app.router.add_patch(f"{PREFIX}/api/outreach/actions/{{action_id}}",
                         update_outreach_action_handler)
