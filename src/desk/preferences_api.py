"""The `/board/preferences` page and its API.

GET returns the current user's expectations: defaults if they have not
saved anything yet, which is the case right after an invitation, since
batch 1 redirects the invitee here. PUT replaces them entirely. A validation
error returns 400 with `{field, message}`: the page highlights the field and
shows the sentence as is, so it is up to the server to write it for a human
— in the reader's language (`src.i18n`).

Extension point: `app[PREFERENCES_SAVED]` is a list of callbacks
`callback(user_id: int, prefs: UserPreferences)`, sync or async, called in
order after each successful save. It is empty in this batch: saving does
not recompute anything yet. Batch 4 plugs stage 2 into it, from `main()`
after `add_board_routes`:

    app[PREFERENCES_SAVED].append(
        lambda uid, prefs: asyncio.to_thread(rescore_user, db, uid, finance))

`asyncio.to_thread` because recomputing the whole stock would block the
event loop of the bot and Telegram. A failing callback is logged and does
not cancel the save.

`POST /board/api/preferences/preview` returns, without saving anything,
what the current form would give on the stock (batch 4 of open
expectations): the same body as PUT, the same validation, and stage 2 of
`personal_scoring.preview`. It needs `app[FINANCE]`, set by `add_routes`;
without it, the preview answers 503 and the page says so. With
`app[COLLECT]` (batch 5), it also says what these expectations would ask of
the collection and their estimated cost (`search_plan.collect_preview`).

No SQL here, as in `api.py`: everything goes through `user_prefs`,
`personal_scoring` and `Database`.
"""
import asyncio
import inspect
import logging
from pathlib import Path

from aiohttp import web

from src import (budget, extensions, fidelity, personal_scoring, places,
                 search_plan, taxonomy, thresholds, user_prefs)
from src.auth.guards import current_user
from src.desk.api import DB
from src.desk.preferences_catalog import (COMPANIES, LANGUAGES, TECHNOLOGIES,
                                          city_options)
from src.i18n import lazy, localise, localise_tree
from src.i18n.web import page as i18n_page
from src.i18n.web import request_language, t
from src.llm import ROLE_FAMILIES

logger = logging.getLogger(__name__)

_STATIC = Path(__file__).parent / "static"

# Typed key, like `DB`: aiohttp deprecates text keys.
PREFERENCES_SAVED = web.AppKey("preferences_saved", list)


async def _notify_saved(app, user_id: int, prefs) -> None:
    """Calls the callbacks; a failure is logged, never propagated."""
    for callback in app[PREFERENCES_SAVED]:
        try:
            result = callback(user_id, prefs)
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.exception(
                "callback after saving expectations failed (user %s)",
                user_id)


async def page(request):
    return i18n_page(request, _STATIC / "preferences.html")


async def start_page(request):
    return i18n_page(request, _STATIC / "start.html")


async def script(request):
    # Type set by hand, as in `api.py`: `mimetypes` reads the Windows
    # registry, which sometimes returns text/plain for .js.
    return web.FileResponse(
        _STATIC / "preferences.js",
        headers={"Content-Type": "application/javascript; charset=utf-8"},
    )


async def style(request):
    return web.FileResponse(
        _STATIC / "preferences.css",
        headers={"Content-Type": "text/css; charset=utf-8"},
    )


# The family labels, for the page. Codes stay the model's
# (`src.llm.ROLE_FAMILIES`): they are what travels. Labels, jobs, sectors,
# countries and levels come from `config/taxonomy.yaml`; the lazy labels are
# translated per request by `localise_tree`.
FAMILY_LABELS = {code: lazy(label)
                 for code, label in taxonomy.FAMILY_LABELS.items()}

_OPTIONS = {
    "role_families": list(ROLE_FAMILIES),
    "family_labels": FAMILY_LABELS,
    "importance_step": user_prefs.IMPORTANCE_STEP,
    "skill_levels": dict(zip(user_prefs.SKILL_LEVELS, map(lazy,
        ("Beginner", "Independent", "Advanced", "Expert")))),
    **taxonomy.options(),
}

# The cities of `finance.cities`, set by `add_routes`. The page makes its
# list of choices from them, and validation checks the reference city
# against them (amendment no. 2, point 14). An empty tuple means "the
# configuration was not passed": the city is then only checked in shape.
CITIES = web.AppKey("finance_cities", tuple)


# The shared finance settings (`config.finance`), set by `add_routes`: the
# preview computes each offer's money and housing with them.
FINANCE = web.AppKey("finance", object)


# The search plan settings (`search_plan.Settings`), set by `add_routes`:
# the preview estimates the collection and its cost with them.
COLLECT = web.AppKey("collect", object)


def _cities(app) -> tuple:
    """The known cities, or an empty tuple if the application has none."""
    return app[CITIES] if CITIES in app else ()


def _payload(request, prefs: user_prefs.UserPreferences) -> dict:
    """What the page receives, on GET as after a successful PUT.

    Both ceilings are computed here rather than in the browser: a single
    implementation of `weighted_score`, the scorer's.
    """
    db = request.app[DB]
    user_id = current_user(request).id
    language = request_language(request)
    return {
        "preferences": user_prefs.to_dict(prefs),
        # Zones store an id (`fr:city:angers`): the page shows the label and
        # knows whether a radius makes sense.
        "zone_places": {z["place"]: places.PLACES[z["place"]].to_dict(language)
                        for z in prefs.zones},
        # The home city's label, for the commute field.
        "home_place": (places.PLACES[prefs.home_place].to_dict(language)
                       if prefs.home_place in places.PLACES else None),
        "updated_at": user_prefs.saved_at(db, user_id),
        "alert_ceiling": user_prefs.alert_ceiling(prefs.weights),
        "digest_floor": user_prefs.digest_floor(prefs.weights),
        "options": localise_tree(language, dict(
            _OPTIONS, cities=list(_cities(request.app)),
            city_options=city_options(_cities(request.app), language),
            technologies=TECHNOLOGIES, languages=LANGUAGES)),
    }


def _refusal(request, field, message):
    return web.json_response(
        {"field": field, "message": localise(request_language(request), message)},
        status=400)


async def get_preferences(request):
    user = current_user(request)
    db = request.app[DB]
    return web.json_response(_payload(request, user_prefs.load(db, user.id)))


async def put_preferences(request):
    user = current_user(request)
    db = request.app[DB]
    try:
        body = await request.json()
    except ValueError:      # JSONDecodeError and UnicodeDecodeError inherit
        return _refusal(request, None, lazy("Unreadable body: JSON expected."))
    try:
        # Cities come from the configuration: it is here, and only here, that
        # an unknown reference city can be refused.
        prefs = user_prefs.validate(body, cities=_cities(request.app) or None)
    except user_prefs.PreferencesError as exc:
        return _refusal(request, exc.field, exc.message)
    user_prefs.save(db, user.id, prefs)
    await _notify_saved(request.app, user.id, prefs)
    return web.json_response(_payload(request, prefs))


async def preview_preferences(request):
    """What the current form would give on the stock, without saving it.

    The body is PUT's, refused the same way, the reference city aside. The
    computation goes through the whole open stock: it runs in a thread, like
    the recomputation that follows a save, so as not to block the bot's
    loop.
    """
    user = current_user(request)
    db = request.app[DB]
    if FINANCE not in request.app:
        return web.json_response(
            {"field": None,
             "message": t(request, "Preview unavailable on this server.")},
            status=503)
    try:
        body = await request.json()
    except ValueError:
        return _refusal(request, None, lazy("Unreadable body: JSON expected."))
    try:
        # Without the cities: a reference city not chosen yet has no money to
        # compute (the axis stays unknown), but it does not prevent seeing
        # one's offers. Saving is what requires it.
        prefs = user_prefs.validate(body)
    except user_prefs.PreferencesError as exc:
        return _refusal(request, exc.field, exc.message)
    scoring = user_prefs.to_scoring(prefs)
    # The thresholds that would really apply: in relative mode, the rank
    # read as points on this account's current scores.
    applied = await asyncio.to_thread(thresholds.effective, db, user.id, scoring)
    result = await asyncio.to_thread(
        personal_scoring.preview, db, user.id, scoring,
        request.app[FINANCE], digest_threshold=applied.digest,
        alert_threshold=applied.alert)
    result["digest_threshold"] = applied.digest
    result["alert_threshold"] = applied.alert
    result["thresholds"] = {"mode": applied.mode, "alert": applied.alert,
                            "digest": applied.digest, "sample": applied.sample}
    result["fidelity"] = await asyncio.to_thread(
        fidelity.summary, db, user.id)
    result["fidelity"]["after"] = await asyncio.to_thread(
        fidelity.what_if, db, user.id, scoring, request.app[FINANCE])
    result["collect"] = None
    if COLLECT in request.app:
        try:
            result["collect"] = await asyncio.to_thread(
                search_plan.collect_preview, db, user,
                user_prefs.to_scoring(prefs), request.app[COLLECT])
        except Exception:
            # The estimate is a bonus: its failure does not withhold the
            # preview.
            logger.exception("collection estimate failed (user %s)", user.id)
    return web.json_response(result)


async def get_suggestions(request):
    """Settings the reader's ratings argue for, on the SAVED expectations:
    a suggestion is applied by saving, so it is read against what is saved.
    """
    user = current_user(request)
    db = request.app[DB]
    weight_suggestions = extensions.current().service("weight_suggestions")
    # Without the Pro service, or the finance settings, nothing to suggest:
    # the page shows no suggestion block.
    if FINANCE not in request.app or weight_suggestions is None:
        return web.json_response({"rho": None, "needed": 0, "suggestions": []})
    try:
        prefs = user_prefs.load(db, user.id)
    except user_prefs.PreferencesError:
        return web.json_response({"rho": None, "needed": 0, "suggestions": []})
    result = await asyncio.to_thread(
        weight_suggestions.suggest, db, user.id, prefs, request.app[FINANCE],
        request_language(request))
    return web.json_response(localise_tree(request_language(request), result))


async def apply_suggestion(request):
    """`{"change": {...}}` as `get_suggestions` gave it: applied to the
    saved expectations, validated and saved like the form (callbacks
    included), and answered like PUT so the page refills itself."""
    user = current_user(request)
    db = request.app[DB]
    try:
        body = await request.json()
    except ValueError:
        return _refusal(request, None, lazy("Unreadable body: JSON expected."))
    change = body.get("change") if isinstance(body, dict) else None
    weight_suggestions = extensions.current().service("weight_suggestions")
    if not isinstance(change, dict) or weight_suggestions is None:
        return _refusal(request, None, lazy("Unknown suggestion."))
    try:
        changed = weight_suggestions.apply(user_prefs.load(db, user.id), change)
    except weight_suggestions.StaleSuggestion:
        return web.json_response(
            {"field": None, "message": t(request, "This setting changed since the "
                                                  "suggestion was made: reload the page.")},
            status=409)
    except ValueError:
        return _refusal(request, None, lazy("Unknown suggestion."))
    try:
        prefs = user_prefs.validate(user_prefs.to_dict(changed),
                                    cities=_cities(request.app) or None)
    except user_prefs.PreferencesError as exc:
        return _refusal(request, exc.field, exc.message)
    user_prefs.save(db, user.id, prefs)
    await _notify_saved(request.app, user.id, prefs)
    logger.info("preferences: suggestion %s applied by user %s",
                change.get("kind"), user.id)
    return web.json_response(_payload(request, prefs))


def _cv_refusal(request, code: str, status: int = 400):
    # Literals inside `t`, so the catalogue test sees each message.
    words = {
        "size": t(request, "This file is over 5 MB: export a lighter PDF."),
        "type": t(request, "Send a PDF, the LinkedIn archive (.zip) or paste the text."),
        "encrypted": t(request, "This PDF is password-protected: export it again without a password."),
        "unreadable": t(request, "This file cannot be read: export the PDF again or paste the text."),
        "empty": t(request, "No text found in this document. A scanned CV is an image: paste its text instead."),
        "unavailable": t(request, "CV reading is not available on this server."),
        budget.BUDGET: t(request, "This month's LLM budget is used up: CV reading is back on the 1st."),
        budget.RATE: t(request, "Too many CVs read in the last hour: try again later."),
        "model": t(request, "The CV could not be read this time: try again in a moment."),
    }
    return web.json_response({"field": None, "code": code,
                              "message": words[code]}, status=status)


# The service an extension provides to read a CV (`extract`, `read`,
# `proposal`, `checked`, `CVError`, `MAX_BYTES`): the Pro `tamis_jobs_pro`.
CV_SERVICE = "cv_import"


async def _cv_input(request, cv_import) -> tuple[bytes, str]:
    """The document's bytes and name, from a form upload or `{"text": ...}`.

    The multipart body is read by hand, in chunks, rather than through
    `request.post()`: aiohttp caps that at 1 MB, under a CV with photos.
    """
    if request.content_type.startswith("multipart/"):
        reader = await request.multipart()
        async for part in reader:
            if getattr(part, "name", None) not in ("file", "text"):
                continue
            data = bytearray()
            while chunk := await part.read_chunk(64 * 1024):
                data.extend(chunk)
                if len(data) > cv_import.MAX_BYTES:
                    raise cv_import.CVError("size")
            return bytes(data), getattr(part, "filename", None) or ""
        raise cv_import.CVError("type")
    try:
        body = await request.json()
    except ValueError:
        raise cv_import.CVError("type") from None
    text = body.get("text") if isinstance(body, dict) else None
    if not isinstance(text, str):
        raise cv_import.CVError("type")
    return text.encode("utf-8"), ""


async def import_cv(request):
    """A CV read into a proposal for the form; nothing is saved.

    `{"proposal": {field: value}, "source": "pdf"|"linkedin"|"text",
    "chars": n}`. The page shows it, the reader picks, the form's save does
    the rest.
    """
    from src.desk.application_api import LLM

    user = current_user(request)
    db = request.app[DB]
    llm = request.app.get(LLM)
    cv_import = extensions.current().service(CV_SERVICE)
    if llm is None or cv_import is None:
        return _cv_refusal(request, "unavailable", 503)
    try:
        data, name = await _cv_input(request, cv_import)
        text, source = await asyncio.to_thread(cv_import.extract, data, name)
    except cv_import.CVError as e:
        return _cv_refusal(request, e.code, 413 if e.code == "size" else 400)
    refused = budget.refusal(db, user, "cv")
    if refused:
        return _cv_refusal(request, refused,
                           402 if refused == budget.BUDGET else 429)
    try:
        raw = await cv_import.read(llm, text, user_id=user.id,
                                   language=request_language(request))
    except Exception as e:  # the model's failures, whatever their type
        logger.error("CV import failed for user %s: %s", user.id, e)
        raw = None
    if raw is None:
        return _cv_refusal(request, "model", 502)
    found = cv_import.proposal(raw)
    try:
        current = user_prefs.load(db, user.id)
    except user_prefs.PreferencesError:
        current = None
    if current is not None:
        found = cv_import.checked(current, found)
    logger.info("CV import: user %s, %s, %d characters, %d fields",
                user.id, source, len(text), len(found))
    return web.json_response({"proposal": found, "source": source,
                              "chars": len(text)})


# Enough to choose, not enough to vacuum up the gazetteer.
_MAX_PLACES = 20


def _limit(request, default: int = 10) -> int:
    try:
        return min(_MAX_PLACES, max(1, int(request.query.get("limit", default))))
    except ValueError:
        return default


async def get_places(request):
    """Zone autocompletion: `?q=ang` -> the places starting that way.

    Reserved to signed-in accounts, like the rest of the board's API, and
    capped at `_MAX_PLACES` results.
    """
    current_user(request)
    kind = request.query.get("kind", "")
    country = request.query.get("country", "").upper()
    if kind and kind not in places.KINDS:
        return _refusal(request, "kind", lazy("Unknown kind of place."))
    if country and country not in _OPTIONS["countries"]:
        return _refusal(request, "country", lazy("Unknown country."))
    found = places.search(request.query.get("q", ""), limit=_limit(request),
                          countries={country} if country else None,
                          kinds={kind} if kind else None)
    language = request_language(request)
    return web.json_response({"places": [p.to_dict(language) for p in found]})


async def get_companies(request):
    """The employers already seen in the stock, for liked or blocked
    companies: `?q=deca` -> `{"companies": ["Decathlon", ...]}`.

    Empty queries show suggestions from the stock and the local catalogue.
    Nonempty queries need two characters.
    """
    current_user(request)
    q = request.query.get("q", "").strip()
    if q and len(q) < 2:
        return web.json_response({"companies": []})
    limit = _limit(request)
    names = request.app[DB].company_names(q, limit=limit)
    seen = {taxonomy.fold(name) for name in names}
    for name in COMPANIES:
        if taxonomy.fold(q) in taxonomy.fold(name) and taxonomy.fold(name) not in seen:
            names.append(name)
            seen.add(taxonomy.fold(name))
    return web.json_response({"companies": names[:limit]})


def add_routes(app: web.Application, db, *, cities=(), finance=None,
               collect=None) -> None:
    """Grafts the preferences routes onto an existing application.

    `app[DB]` is only set if missing: grafted by `desk.api.add_routes`, they
    share the board's database. `cities` are the keys of `finance.cities`;
    without them, the reference city is only checked in shape. `finance`
    (`config.finance`) serves the preview; without it, it answers 503.
    `collect` (`search_plan.Settings`) adds the collection and cost estimate
    to it; without it, `collect` is null.
    """
    if DB not in app:
        app[DB] = db
    if CITIES not in app:
        app[CITIES] = tuple(cities)
    if finance is not None and FINANCE not in app:
        app[FINANCE] = finance
    if collect is not None and COLLECT not in app:
        app[COLLECT] = collect
    if PREFERENCES_SAVED not in app:
        app[PREFERENCES_SAVED] = []
    # The guided first-run questionnaire: the same document, five screens.
    app.router.add_get("/board/start", start_page)
    app.router.add_get("/board/preferences", page)
    # aiohttp does not normalise the trailing slash: same reason as
    # `/board/`.
    app.router.add_get("/board/preferences/", page)
    app.router.add_get("/board/preferences.js", script)
    app.router.add_get("/board/preferences.css", style)
    app.router.add_get("/board/api/preferences", get_preferences)
    app.router.add_put("/board/api/preferences", put_preferences)
    app.router.add_post("/board/api/preferences/preview", preview_preferences)
    app.router.add_get("/board/api/preferences/suggestions", get_suggestions)
    app.router.add_post("/board/api/preferences/suggestions/apply",
                        apply_suggestion)
    app.router.add_post("/board/api/preferences/cv", import_cv)
    app.router.add_get("/board/api/places", get_places)
    app.router.add_get("/board/api/companies", get_companies)
