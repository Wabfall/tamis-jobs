"""Adding an offer by hand from the board: read a URL, check, save.

Two steps on purpose. Reading only drafts (nothing is written, nothing is
paid): the user sees what was understood and corrects it. Saving creates the
private offer, rates it, and files it where the user says — to prepare, or
already sent on such day through such channel.
"""
import logging
from datetime import date, datetime, time, timezone

from aiohttp import web

from src import manual_offer
from src.auth.guards import current_user
from src.i18n.web import tr
from src.opportunities import CHANNELS

logger = logging.getLogger(__name__)

SEARCH = web.AppKey("manual_search", object)


def _db(request):
    from src.desk.api import DB
    return request.app[DB]


async def _body(request) -> dict:
    from src.desk.api import _json_body
    return await _json_body(request)


def _error(e: manual_offer.ManualOfferError) -> web.Response:
    words = {
        "url": tr("Paste a web address starting with http:// or https://."),
        "private": tr("This address does not lead to a public site."),
        "dns": tr("This site cannot be found."),
        "field": tr("The title and the company are required."),
    }
    return web.json_response(
        {"error": words.get(e.code, tr("This address cannot be read.")),
         "code": e.code}, status=400)


async def read_handler(request):
    body = await _body(request)
    try:
        draft = await manual_offer.read_url(str(body.get("url") or ""))
    except manual_offer.ManualOfferError as e:
        return _error(e)
    known = manual_offer.existing_id(_db(request), draft.url,
                                     current_user(request).id)
    return web.json_response({"draft": draft.as_dict(), "existing": known})


async def add_handler(request):
    from src.desk.api import BOARD_FINANCE
    from src.desk.application_api import LLM

    body = await _body(request)
    try:
        url = manual_offer.canonical(str(body.get("url") or ""))
        fields = manual_offer.clean_fields(body)
    except manual_offer.ManualOfferError as e:
        return _error(e)

    status = body.get("status", "todo")
    if status not in ("todo", "sent"):
        raise web.HTTPBadRequest(text=tr("unknown status: {value}",
                                         value=repr(status)))
    channel = body.get("channel")
    if channel is not None and channel not in CHANNELS:
        raise web.HTTPBadRequest(text=tr("unknown channel: {value}",
                                         value=repr(channel)))
    sent_at = None
    if status == "sent" and body.get("sent_on"):
        try:
            day = date.fromisoformat(body["sent_on"])
        except (TypeError, ValueError):
            raise web.HTTPBadRequest(text=tr("date expected as YYYY-MM-DD"))
        if day > date.today():
            raise web.HTTPBadRequest(text=tr("the sending date is in the future"))
        sent_at = datetime.combine(day, time(12), tzinfo=timezone.utc)

    finance = request.app.get(BOARD_FINANCE)
    if finance is None:
        return web.json_response(
            {"error": tr("Adding offers is not available on this server.")},
            status=503)
    db = _db(request)
    user = current_user(request)
    job_id, created = await manual_offer.add(
        db, request.app.get(LLM), user, url, fields, finance=finance,
        search=request.app.get(SEARCH))
    if status == "sent":
        db.set_application_status(job_id, "sent", user_id=user.id,
                                  source="web", at=sent_at)
        if channel:
            db.set_application_channel(job_id, channel, user_id=user.id)
    return web.json_response({"id": job_id, "created": created})


def add_routes(app: web.Application, *, search=None) -> None:
    if search is not None:
        app[SEARCH] = search
    app.router.add_post("/board/api/manual/read", read_handler)
    app.router.add_post("/board/api/manual", add_handler)
