"""The notebook API: same local access as the other board pages.

Responses go through `localise_tree`: the labels of `src.opportunities` are
lazy texts, translated here for the reader."""
from pathlib import Path

from aiohttp import web

from src.auth.guards import current_user
from src.i18n import gettext, localise, localise_tree
from src.i18n.web import page as i18n_page
from src.i18n.web import request_language, t
from src.opportunities import CHANNELS, STAGES, OpportunityWorkspace, today

WORKSPACE = web.AppKey("opportunity_workspace", OpportunityWorkspace)
STATIC = Path(__file__).parent / "static"
PREFIX = "/board/api/opportunities"


def _target(request):
    return request.match_info["kind"], request.match_info["target_id"]


async def _body(request):
    try:
        body = await request.json()
    except Exception:
        raise web.HTTPBadRequest(
            text=t(request, "JSON object expected")) from None
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text=t(request, "JSON object expected"))
    return body


async def index(request):
    ws = request.app[WORKSPACE]
    user_id = current_user(request).id
    # The reader's own profile, never account no. 1's (audit bug 2).
    profile = ws.profile_for(user_id)
    return web.json_response(localise_tree(request_language(request), dict(
        today=today().isoformat(),
        targets=ws.shortlist(user_id=user_id), stages=STAGES, channels=CHANNELS,
        review=ws.review(user_id=user_id), proof_library=profile["preuves"],
        profile=dict(positioning=profile["recherche"]["positionnement"],
                     mobility=profile["recherche"]["mobilite"],
                     availability=profile["situation"]["disponibilite"]),
    )))


def _call(request, method, *args):
    try:
        return getattr(request.app[WORKSPACE], method)(
            *_target(request), *args, user_id=current_user(request).id)
    except LookupError as error:
        raise web.HTTPNotFound(
            text=localise(request_language(request), error)) from None
    except ValueError as error:
        raise web.HTTPBadRequest(
            text=localise(request_language(request), error)) from None


def _detail(request):
    return localise_tree(request_language(request), _call(request, "detail"))


async def detail(request):
    return web.json_response(_detail(request))


async def observation(request):
    _call(request, "save_observation", request.match_info["criterion"], await _body(request))
    return web.json_response(_detail(request))


async def event(request):
    event_id = _call(request, "add_event", await _body(request))
    return web.json_response({"id": event_id}, status=201)


async def delete_event(request):
    if not _call(request, "delete_event", int(request.match_info["event_id"])):
        raise web.HTTPNotFound(text=t(request, "unknown stage"))
    return web.Response(status=204)


def preparation_markdown(data, language=None):
    """The interview preparation sheet; `data` is an already translated
    detail."""
    def tr(msgid, **params):
        return gettext(language, msgid, **params)

    prep = data["preparation"]
    lines = ["# " + tr("Interview — {label}", label=data["label"]), "",
             "## " + tr("Positioning"),
             prep["pitch"] or tr("Profile not configured."), "",
             "## " + tr("Availability"),
             prep["availability"] or tr("To specify."), "",
             "## " + tr("Proofs to present")]
    for proof in data["proofs"]:
        lines += [f'### {proof["titre"]}']
        lines += [text for text in (proof["contexte"], proof["contribution"],
                                    proof["resultat"]) if text]
        if proof["a_preparer"]:
            lines.append(tr("To prepare: {what}", what=proof["a_preparer"]))
        lines.append("")
    if not data["proofs"]:
        lines.append(tr("Pick a proof from the library after reading the offer."))
    lines += ["", "## " + tr("Questions to ask")] + [f"- {q}" for q in data["unknowns"]]
    lines += ["", "## " + tr("Observations gathered")]
    for item in data["criteria"]:
        if item["verdict"] != "unknown":
            lines.append("- " + tr("{label}: {note} ({source}, {date})",
                                   label=item["label"], note=item["note"],
                                   source=item["source"],
                                   date=item["observed_on"]))
    lines += ["", "## " + tr("Suggested practice")]
    lines += [f"- {e}" for e in prep["exercises"]]
    lines += ["", tr("Suggested exercises, not questions announced by the employer."), ""]
    return "\n".join(lines)


async def export(request):
    language = request_language(request)
    content = preparation_markdown(_detail(request), language)
    filename = gettext(language, "interview-preparation.md")
    return web.Response(
        text=content, content_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


async def page(request):
    return i18n_page(request, STATIC / "opportunities.html")


async def script(request):
    return web.FileResponse(
        STATIC / "opportunities.js",
        headers={"Content-Type": "application/javascript; charset=utf-8"},
    )


def add_routes(app, db, profile=None):
    app[WORKSPACE] = OpportunityWorkspace(db, profile)
    app.router.add_get("/board/opportunities", page)
    app.router.add_get("/board/opportunities/", page)
    app.router.add_get("/board/opportunities.js", script)
    app.router.add_get(PREFIX, index)
    base = PREFIX + "/{kind:job|account}/{target_id}"
    app.router.add_get(base, detail)
    app.router.add_get(base + "/preparation.md", export)
    app.router.add_put(base + "/criteria/{criterion}", observation)
    app.router.add_post(base + "/events", event)
    app.router.add_delete(base + "/events/{event_id:[0-9]+}", delete_event)
