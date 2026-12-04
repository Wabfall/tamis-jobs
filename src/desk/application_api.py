"""The application from the board: its file, its history, its follow-up date.

Generating the file is the Pro `application_pack` service, the same as
Telegram's 📄 button (same profile, budget, hourly rate); without it the board
still reads and edits a file written by hand.
"""
import logging
from datetime import date, datetime, timedelta, timezone

from aiohttp import web

from src import applications, extensions, reminders
from src.auth.guards import current_user
from src.i18n import gettext
from src.i18n.web import request_language, tr
from src.opportunities import today

logger = logging.getLogger(__name__)

# The model client, None when the board runs without one (tests, a local
# board): generating then answers 503, reading and editing still work.
LLM = web.AppKey("application_llm", object)
LETTERS_DIR = web.AppKey("letters_dir", str)


def _db(request):
    from src.desk.api import DB
    return request.app[DB]


def _job_or_404(request):
    from src.desk.api import _job_or_404 as find
    return find(request)


async def _body(request) -> dict:
    from src.desk.api import _json_body
    return await _json_body(request)


def _letters(request) -> str:
    return request.app.get(LETTERS_DIR, "data/letters")


def _payload(request, job) -> dict:
    user = current_user(request)
    db = _db(request)
    return {
        "application": db.get_application(job.id, user_id=user.id),
        "dossier": applications.read(db, user.id, job.id,
                                     letters_dir=_letters(request)),
        "can_generate": (request.app.get(LLM) is not None
                         and applications.pack() is not None),
        "sent": applications.sent_copies(db, user.id, job.id,
                                         letters_dir=_letters(request)),
    }


async def sent_handler(request):
    """The application file as it was sent on a given day, as Markdown."""
    job = _job_or_404(request)
    user = current_user(request)
    text = applications.read_sent(_db(request), user.id, job.id,
                                  request.match_info["day"], letters_dir=_letters(request))
    if text is None:
        raise web.HTTPNotFound(text=tr("no file sent that day"))
    return web.Response(text=text, content_type="text/markdown", charset="utf-8",
                        headers={"Content-Disposition": f'attachment; filename="sent-{request.match_info["day"]}.md"'})


async def application_handler(request):
    job = _job_or_404(request)
    return web.json_response(_payload(request, job))


# The HTTP status of a refusal, by code: the same reasons as on Telegram.
_REFUSAL_STATUS = {applications.NO_PROFILE: 422, applications.BUDGET: 402,
                   applications.RATE: 429}


def _refusal(code: str) -> web.Response:
    # Literals inside `tr`, so the catalogue test sees each message.
    words = {
        applications.NO_PROFILE: tr("Your free profile is empty: fill it in "
                                    "under My expectations first."),
        applications.BUDGET: tr("This month's LLM budget is used up: no new "
                                "file until the 1st."),
        applications.RATE: tr("Too many files in the last hour: try again "
                              "later."),
    }[code]
    return web.json_response({"error": words, "code": code},
                             status=_REFUSAL_STATUS[code])


async def generate_handler(request):
    job = _job_or_404(request)
    llm = request.app.get(LLM)
    pack = applications.pack()
    if llm is None or pack is None:
        return web.json_response(
            {"error": tr("File generation is not available on this server.")},
            status=503)
    user = current_user(request)
    db = _db(request)
    try:
        await pack.generate(
            db, llm, user, job, letters_dir=_letters(request),
            language=request_language(request), source="web")
    except applications.DossierRefused as refused:
        return _refusal(refused.code)
    except Exception as e:  # the model's failures, whatever their type
        logger.error("board: file generation failed for %s: %s", job.id, e)
        return web.json_response(
            {"error": tr("Generation failed: {error}", error=str(e))},
            status=502)
    logger.info("board: file generated for %s by account %s", job.id, user.id)
    return web.json_response(_payload(request, job))


async def save_handler(request):
    job = _job_or_404(request)
    text = (await _body(request)).get("text")
    if not isinstance(text, str) or not text.strip():
        raise web.HTTPBadRequest(text=tr("text expected"))
    if len(text) > applications.MAX_DOSSIER_CHARS:
        raise web.HTTPBadRequest(text=tr("file too long"))
    user = current_user(request)
    applications.save(_db(request), user.id, job, text,
                      letters_dir=_letters(request))
    return web.json_response(_payload(request, job))


async def follow_up_handler(request):
    job = _job_or_404(request)
    day = (await _body(request)).get("date")
    if day is not None:
        try:
            day = date.fromisoformat(day).isoformat()
        except (TypeError, ValueError):
            raise web.HTTPBadRequest(text=tr("date expected as YYYY-MM-DD"))
    user = current_user(request)
    if not _db(request).set_follow_up(job.id, day, user_id=user.id):
        raise web.HTTPNotFound(text=tr("no application for this offer"))
    return web.json_response({"follow_up_at": day})


async def follow_up_done_handler(request):
    """"I followed up": counted, and the next reminder planned (J+14) or
    none after the second."""
    job = _job_or_404(request)
    user = current_user(request)
    done = reminders.mark_done(_db(request), job.id, user_id=user.id,
                               today=today())
    if done is None:
        raise web.HTTPConflict(text=tr("no application awaiting a reply"))
    return web.json_response(done)


MAX_PLACE = 300


async def interview_handler(request):
    """The next interview: `{"at": "<ISO instant with offset>" | null,
    "place": "..."}`. The page sends the reader's local time with its offset:
    the server never guesses a time zone."""
    job = _job_or_404(request)
    body = await _body(request)
    at, place = body.get("at"), body.get("place")
    if at is not None:
        try:
            if not isinstance(at, str):
                raise ValueError
            at = reminders.parse_instant(at).isoformat(timespec="minutes")
        except ValueError:
            raise web.HTTPBadRequest(text=tr(
                "date and time expected, with their time zone"))
    if place is not None and (not isinstance(place, str)
                              or len(place) > MAX_PLACE):
        raise web.HTTPBadRequest(text=tr("place: {max} characters at most",
                                         max=MAX_PLACE))
    user = current_user(request)
    if not _db(request).set_interview(job.id, at, (place or "").strip() or None,
                                      user_id=user.id):
        raise web.HTTPNotFound(text=tr("no application for this offer"))
    return web.json_response(_payload(request, job))


def _origin(request) -> str:
    from src.desk.account_api import PUBLIC_ORIGIN
    return request.app.get(PUBLIC_ORIGIN, "")


def _calendar(request, interviews, filename: str) -> web.Response:
    user = current_user(request)
    text = reminders.calendar(
        interviews, user_id=user.id, board_url=_origin(request),
        title=gettext(request_language(request), "Interview"))
    return web.Response(
        text=text, content_type="text/calendar", charset="utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'})


async def interview_ics_handler(request):
    job = _job_or_404(request)
    user = current_user(request)
    found = [i for i in _db(request).get_interviews(user_id=user.id)
             if i["job_id"] == job.id]
    if not found:
        raise web.HTTPNotFound(text=tr("no interview planned for this offer"))
    return _calendar(request, found, "interview.ics")


async def interviews_ics_handler(request):
    """Every interview from yesterday on, in one file."""
    user = current_user(request)
    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    return _calendar(request, _db(request).get_interviews(
        user_id=user.id, since=since), "interviews.ics")


async def funnel_handler(request):
    """The weekly funnel: the Pro `funnel` service. Without it the answer
    says so (`available: false`) rather than failing: the workbench asks on
    every visit and keeps its steering panel hidden."""
    import asyncio
    funnel = extensions.current().service("funnel")
    if funnel is None:
        return web.json_response({"available": False})
    user = current_user(request)
    data = await asyncio.to_thread(funnel.summary, _db(request), user.id)
    return web.json_response(data)


def add_routes(app: web.Application, *, llm=None,
               letters_dir: str = "data/letters") -> None:
    if llm is not None:
        app[LLM] = llm
    app[LETTERS_DIR] = letters_dir
    base = "/board/api/jobs/{job_id}"
    app.router.add_get(f"{base}/application", application_handler)
    app.router.add_post(f"{base}/dossier", generate_handler)
    app.router.add_put(f"{base}/dossier", save_handler)
    app.router.add_post(f"{base}/follow-up", follow_up_handler)
    app.router.add_post(f"{base}/follow-up/done", follow_up_done_handler)
    app.router.add_post(f"{base}/interview", interview_handler)
    app.router.add_get(f"{base}/interview.ics", interview_ics_handler)
    app.router.add_get(f"{base}/sent/{{day}}", sent_handler)
    app.router.add_get("/board/api/interviews.ics", interviews_ics_handler)
    app.router.add_get("/board/api/funnel", funnel_handler)
