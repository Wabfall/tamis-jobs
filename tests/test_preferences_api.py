"""The routes of the preferences form.

aiohttp's TestClient/TestServer, not pytest-aiohttp: pytest.ini declares
asyncio_mode = auto with pytest-asyncio, and the two plugins fight over the
event loop.

A test middleware sets `request["user"]` as batch 1's does: authentication is
not the subject here (see test_preferences_auth.py).
"""
import contextlib
import re
from dataclasses import fields
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src.database import Database
from src.desk.preferences_api import PREFERENCES_SAVED, add_routes
from src.llm import ROLE_FAMILIES
from src.user_prefs import UserPreferences, load, saved_at, to_dict
from src.users import UserRepository

STATIC = Path(__file__).parent.parent / "src" / "desk" / "static"


def _as(user):
    @web.middleware
    async def middleware(request, handler):
        request["user"] = user
        request["impersonator"] = None
        return await handler(request)
    return middleware


@contextlib.asynccontextmanager
async def _client(db, user, on_saved=(), cities=()):
    app = web.Application(middlewares=[_as(user)])
    add_routes(app, db, cities=cities)
    app[PREFERENCES_SAVED].extend(on_saved)
    async with TestClient(TestServer(app)) as client:
        yield client


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "prefs.db"))


@pytest.fixture
def alice(db):
    return UserRepository(db).create("alice@example.fr", "Alice",
                                     "un mot de passe assez long")


@pytest.fixture
def bob(db):
    return UserRepository(db).create("bob@example.fr", "Bob",
                                     "un mot de passe assez long")


async def test_a_new_user_reads_the_defaults(db, alice):
    async with _client(db, alice) as client:
        resp = await client.get("/board/api/preferences")

        assert resp.status == 200
        body = await resp.json()
    assert body["preferences"] == to_dict(UserPreferences())
    assert body["updated_at"] is None           # the page shows "Premier passage" (French default)
    assert body["alert_ceiling"] == 74
    assert body["digest_floor"] == 59
    assert body["options"]["role_families"] == list(ROLE_FAMILIES)
    assert body["options"]["importance_step"] == 7


async def test_a_valid_form_is_saved_and_sent_back(db, alice):
    form = to_dict(UserPreferences())
    form["zones"] = [{"place": "fr:region:bretagne", "radius_km": 0,
                      "bonus": 10, "excluded": False}]

    async with _client(db, alice) as client:
        resp = await client.put("/board/api/preferences", json=form)

        assert resp.status == 200
        body = await resp.json()
    assert body["preferences"]["zones"] == form["zones"]
    assert body["updated_at"] is not None
    assert load(db, alice.id).zones == form["zones"]


async def test_a_refused_form_names_the_field_and_says_why(db, alice):
    form = to_dict(UserPreferences())
    form["alert_threshold"] = 90

    async with _client(db, alice) as client:
        resp = await client.put("/board/api/preferences", json=form)

        assert resp.status == 400
        body = await resp.json()
    assert body["field"] == "alert_threshold"
    assert "74" in body["message"]
    assert saved_at(db, alice.id) is None      # nothing written


async def test_an_unknown_field_is_a_400_that_names_it(db, alice):
    async with _client(db, alice) as client:
        resp = await client.put("/board/api/preferences", json={"seuil": 3})

        assert resp.status == 400
        assert (await resp.json())["field"] == "seuil"


async def test_an_unreadable_body_is_a_400_not_a_500(db, alice):
    async with _client(db, alice) as client:
        resp = await client.put("/board/api/preferences", data="pas du json",
                                headers={"Content-Type": "application/json"})

        assert resp.status == 400
        body = await resp.json()
    assert body["field"] is None
    assert body["message"]


async def test_a_json_list_is_a_400(db, alice):
    async with _client(db, alice) as client:
        resp = await client.put("/board/api/preferences", json=[1, 2])

        assert resp.status == 400
        assert (await resp.json())["field"] is None


async def test_the_known_cities_travel_to_the_page_and_guard_the_form(db, alice):
    """Amendment no. 2: the page offers the cities, and the server refuses
    those it does not know. The other tests mount the application without
    cities, hence without this check: that is the case of a call without the
    config."""
    form = to_dict(UserPreferences())
    form["baseline_city"] = "narnia"

    async with _client(db, alice, cities=("barcelona", "nantes")) as client:
        view = await client.get("/board/api/preferences")
        resp = await client.put("/board/api/preferences", json=form)

        assert (await view.json())["options"]["cities"] == ["barcelona", "nantes"]
        assert resp.status == 400
        body = await resp.json()
    assert body["field"] == "baseline_city"
    # Audit bug 9: the message names the wrong city, not the 45 raw keys.
    assert "narnia" in body["message"] and "barcelona" not in body["message"]


async def test_a_new_account_saves_without_a_reference_city(db, alice):
    """Audit bug 9: Angers, Brest or Rouen are not in the cost table. An
    account there saves with an empty city; its money axis stays unknown."""
    form = to_dict(UserPreferences())
    form["baseline_city"] = ""

    async with _client(db, alice, cities=("barcelona", "nantes")) as client:
        resp = await client.put("/board/api/preferences", json=form)

    assert resp.status == 200, await resp.text()


async def test_one_user_never_writes_the_preferences_of_another(db, alice, bob):
    form = to_dict(UserPreferences())
    form["digest_size"] = 9

    async with _client(db, alice) as client:
        await client.put("/board/api/preferences", json=form)
    async with _client(db, bob) as client:
        resp = await client.get("/board/api/preferences")

        assert (await resp.json())["preferences"]["digest_size"] == 5
    assert load(db, alice.id).digest_size == 9


async def test_the_saved_hooks_see_the_saved_preferences(db, alice):
    """Batch 4's extension point: it will plug the stage 2 recomputation there.
    The callback must see the preferences already written."""
    seen = []

    def callback(user_id, prefs):
        seen.append((user_id, prefs.digest_size, load(db, user_id).digest_size))

    form = to_dict(UserPreferences())
    form["digest_size"] = 7
    async with _client(db, alice, on_saved=[callback]) as client:
        resp = await client.put("/board/api/preferences", json=form)

    assert resp.status == 200
    assert seen == [(alice.id, 7, 7)]


async def test_an_async_hook_is_awaited(db, alice):
    seen = []

    async def callback(user_id, prefs):
        seen.append(user_id)

    async with _client(db, alice, on_saved=[callback]) as client:
        await client.put("/board/api/preferences", json=to_dict(UserPreferences()))

    assert seen == [alice.id]


async def test_a_failing_hook_does_not_undo_the_save(db, alice, caplog):
    """The preferences are written; a late score is caught up at the next
    cycle. Returning 500 would make the user believe nothing was taken."""
    def broken(user_id, prefs):
        raise RuntimeError("recalcul en panne")

    async with _client(db, alice, on_saved=[broken]) as client:
        resp = await client.put("/board/api/preferences", json=to_dict(UserPreferences()))

    assert resp.status == 200
    assert saved_at(db, alice.id) is not None
    assert "recalcul en panne" in caplog.text


async def test_a_refused_form_calls_no_hook(db, alice):
    seen = []
    form = to_dict(UserPreferences())
    form["alert_threshold"] = 90

    async with _client(db, alice, on_saved=[lambda u, p: seen.append(u)]) as client:
        await client.put("/board/api/preferences", json=form)

    assert seen == []


async def test_the_page_and_its_script_are_served(db, alice):
    async with _client(db, alice) as client:
        page = await client.get("/board/preferences")
        bar = await client.get("/board/preferences/")
        script = await client.get("/board/preferences.js")

    assert page.status == 200 and page.content_type == "text/html"
    assert bar.status == 200
    assert script.status == 200
    assert script.content_type == "application/javascript"


def test_the_page_has_a_control_for_every_field():
    """The page, the JS and the schema talk about the same fields. A dataclass
    field without a control in the page would revert to its default at every
    save, since PUT replaces everything.

    Families have one selector per family (`data-family`), which the JS folds
    into `wanted_families` and `excluded_families`. The editors (roles, zones,
    sectors, companies) carry `data-field` on their container; their state
    lives in the JS.
    """
    html = (STATIC / "preferences.html").read_text(encoding="utf-8")

    js = (STATIC / "preferences.js").read_text(encoding="utf-8")

    in_page = set(re.findall(r'data-field="([a-z_]+)"', html))
    in_page |= {"wanted_families", "excluded_families"}
    # Fields without a control, copied from the loaded document (`CARRIED`).
    postponed = re.search(r"var CARRIED = \[([^\]]*)\]", js).group(1)
    in_page |= set(re.findall(r'"([a-z_]+)"', postponed))

    assert in_page == {f.name for f in fields(UserPreferences)}


def test_the_page_talks_to_its_api():
    html = (STATIC / "preferences.html").read_text(encoding="utf-8")
    js = (STATIC / "preferences.js").read_text(encoding="utf-8")

    assert 'src="/board/preferences.js"' in html
    assert 'src="/board/session-banner.js"' in html   # batch 2 banner
    assert '"/board/api/preferences"' in js


# --- zones (schema 3) --------------------------------------------------------

async def test_the_places_are_searched_by_their_beginning(db, alice):
    async with _client(db, alice) as client:
        resp = await client.get("/board/api/places", params={"q": "ange"})

        assert resp.status == 200
        body = await resp.json()
    first = body["places"][0]
    assert first == {"id": "fr:city:angers", "kind": "city",
                       "label": "Angers (49)", "name": "Angers", "country": "FR",
                       "dept": "49", "region_label": "Pays de la Loire",
                       "country_label": "France"}


async def test_regions_come_before_cities_and_the_list_is_bounded(db, alice):
    async with _client(db, alice) as client:
        resp = await client.get("/board/api/places",
                                params={"q": "bretagne", "limit": "500"})
        body = await resp.json()
        empty = await (await client.get("/board/api/places?q=a")).json()

    assert body["places"][0]["id"] == "fr:region:bretagne"
    assert len(body["places"]) <= 20
    assert empty == {"places": []}          # one letter is not enough


async def test_the_payload_names_the_places_of_the_zones(db, alice):
    form = to_dict(UserPreferences())
    form["zones"] = [{"place": "fr:dept:44", "radius_km": 0, "bonus": 5,
                      "excluded": False}]

    async with _client(db, alice) as client:
        resp = await client.put("/board/api/preferences", json=form)
        body = await resp.json()

    assert body["zone_places"]["fr:dept:44"]["label"] == "Loire-Atlantique (44)"


async def test_an_unknown_place_is_a_400_on_its_zone(db, alice):
    form = to_dict(UserPreferences())
    form["zones"] = [{"place": "fr:city:ys", "radius_km": 0, "bonus": 5,
                      "excluded": False}]

    async with _client(db, alice) as client:
        resp = await client.put("/board/api/preferences", json=form)
        body = await resp.json()

    assert resp.status == 400
    assert body["field"] == "zones.0"


# --- the preview, companies (batch 4 of open preferences) --------------------

def _stock(db):
    """Three open jobs: two in Paris, one internship in Lyon at Decathlon."""
    from tests.conftest import make_job
    for i, (title, company, location) in enumerate([
        ("Data Engineer", "Algolia", "Paris, France"),
        ("Analytics Engineer", "Deezer", "Paris, France"),
        ("Stage data engineer", "Decathlon", "Lyon, France"),
    ]):
        db.save(make_job(url=f"https://example.com/{i}", title=title,
                         company=company, location=location),
                filter_reason=None)


@contextlib.asynccontextmanager
async def _client_with_finance(db, user):
    from tests.scoring_fixtures import make_finance
    app = web.Application(middlewares=[_as(user)])
    add_routes(app, db, cities=("barcelona", "paris"), finance=make_finance())
    async with TestClient(TestServer(app)) as client:
        yield client


def _form(**changes):
    form = to_dict(UserPreferences())
    form["baseline_city"] = "barcelona"
    # Least privilege: with no job, an account wants no offer at all.
    form["jobs"] = ["data_engineer", "analytics_engineer"]
    form.update(changes)
    return form


async def test_the_preview_judges_the_stock_without_saving(db, alice):
    _stock(db)
    async with _client_with_finance(db, alice) as client:
        resp = await client.post("/board/api/preferences/preview",
                                 json=_form(title_exclude=["stage"]))
        assert resp.status == 200
        body = await resp.json()

    assert body["stock"] == 3
    assert body["kept"] == 2
    assert body["excluded"] == {"titre": 1}
    assert {job["company"] for job in body["top"]} == {"Algolia", "Deezer"}
    assert body["digest_threshold"] == 55 and body["alert_threshold"] == 74
    assert 0 <= body["alert"] <= body["digest"] <= body["kept"]
    # Nothing is saved: neither the preferences nor a score.
    assert saved_at(db, alice.id) is None
    from src.personal_scoring import UserScores
    assert UserScores(db).rows(alice.id) == {}


async def test_the_preview_follows_the_form_not_the_saved_preferences(db, alice):
    _stock(db)
    async with _client_with_finance(db, alice) as client:
        before = await (await client.post("/board/api/preferences/preview",
                                          json=_form())).json()
        after = await (await client.post(
            "/board/api/preferences/preview",
            json=_form(companies_blocked=["Deezer", "Algolia"]))).json()

    assert before["kept"] == 3
    assert after["kept"] == 1 and after["excluded"] == {"entreprise": 2}


async def test_a_refused_preview_names_the_field(db, alice):
    async with _client_with_finance(db, alice) as client:
        resp = await client.post("/board/api/preferences/preview",
                                 json=_form(countries=[]))
        assert resp.status == 400
        assert (await resp.json())["field"] == "countries"


async def test_without_finance_the_preview_says_it_is_unavailable(db, alice):
    async with _client(db, alice) as client:
        resp = await client.post("/board/api/preferences/preview", json=_form())
        assert resp.status == 503
        assert "indisponible" in (await resp.json())["message"]


async def test_the_companies_come_from_the_stock(db, alice):
    _stock(db)
    async with _client(db, alice) as client:
        short = await (await client.get("/board/api/companies?q=d")).json()
        two = await (await client.get("/board/api/companies?q=de")).json()
        joker = await (await client.get("/board/api/companies?q=%25%25")).json()

    assert short == {"companies": []}
    assert two == {"companies": ["Decathlon", "Deezer"]}
    assert joker == {"companies": []}     # "%" is a character, not a wildcard


async def test_the_options_show_the_keywords_of_each_job(db, alice):
    async with _client(db, alice) as client:
        body = await (await client.get("/board/api/preferences")).json()

    job = {j["id"]: j for j in body["options"]["jobs"]}["data_engineer"]
    assert "data engineer" in job["search"]
    assert job["match"]


async def test_the_stylesheet_is_served(db, alice):
    async with _client(db, alice) as client:
        resp = await client.get("/board/preferences.css")
        assert resp.status == 200 and resp.content_type == "text/css"


def test_the_page_uses_the_design_system_and_its_steps():
    html = (STATIC / "preferences.html").read_text(encoding="utf-8")

    assert 'href="/board/design-system.css"' in html
    assert 'src="/board/shell.js"' in html
    assert 'data-page="preferences"' in html
    steps = re.findall(r'data-step="([a-z]+)"', html)
    panels = re.findall(r'data-step-panel="([a-z]+)"', html)
    assert steps == panels == ["jobs", "profile", "places", "terms", "passions", "notify"]
    assert 'role="tablist"' in html and 'id="reset"' in html
    assert 'id="step-next"' not in html
    assert 'id="advanced"' in html and "<details" in html


async def test_the_preview_does_not_wait_for_a_reference_city(db, alice):
    """An invitee has no city yet: they still see their jobs."""
    _stock(db)
    async with _client_with_finance(db, alice) as client:
        resp = await client.post("/board/api/preferences/preview",
                                 json=_form(baseline_city=""))
        assert resp.status == 200
        assert (await resp.json())["kept"] == 3




async def test_without_collect_settings_the_preview_has_no_estimate(db, alice):
    async with _client_with_finance(db, alice) as client:
        body = await (await client.post("/board/api/preferences/preview",
                                         json=_form())).json()

    assert body["collect"] is None


async def test_places_filter_kind_and_country_before_limiting(db, alice):
    async with _client(db, alice) as client:
        response = await client.get("/board/api/places", params={
            "q": "san", "kind": "city", "country": "ES", "limit": "3"})
        assert response.status == 200
        entries = (await response.json())["places"]
        assert entries and len(entries) <= 3
        assert all(p["kind"] == "city" and p["country"] == "ES" for p in entries)
        assert all(p["country_label"] == "Espagne" and p["region_label"] for p in entries)


@pytest.mark.parametrize("params, field", [({"kind": "street"}, "kind"),
                                         ({"country": "XX"}, "country")])
async def test_unknown_place_filters_are_explained(db, alice, params, field):
    async with _client(db, alice) as client:
        response = await client.get("/board/api/places", params=dict(q="loire", **params))
        assert response.status == 400
        assert (await response.json())["field"] == field


async def test_catalogues_offer_aliases_and_only_known_finance_cities(db, alice):
    async with _client(db, alice, cities=("barcelona", "paris")) as client:
        body = await (await client.get("/board/api/preferences")).json()
    options = body["options"]
    tech = {entry["value"]: entry for entry in options["technologies"]}
    assert "k8s" in tech["kubernetes"]["aliases"]
    assert "postgres" in tech["postgresql"]["aliases"]
    assert options["languages"]["en"] == "Anglais"
    assert {c["value"] for c in options["city_options"]} == {"paris", "barcelona"}
    assert next(c["label"] for c in options["city_options"] if c["value"] == "barcelona") == "Barcelona, Espagne"


async def test_companies_are_suggested_before_the_first_collection(db, alice):
    async with _client(db, alice) as client:
        suggestions = await (await client.get("/board/api/companies?limit=5")).json()
        searched = await (await client.get("/board/api/companies?q=mistral")).json()
    assert len(suggestions["companies"]) == 5
    assert "Decathlon" in suggestions["companies"]
    assert searched == {"companies": ["Mistral AI"]}


async def test_guided_fields_are_saved_and_returned_without_losing_legacy_values(db, alice):
    form = _form(stack_known=["python"], stack_known_levels={"python": "advanced"},
                 levels=["junior", "confirme"], excluded_levels=["internship", "lead"],
                 remote_countries=["FR"], profile_details={"goals": "Streaming"},
                 profile_text="Previous profile", title_penalty={"senior": 7})
    async with _client(db, alice) as client:
        response = await client.put("/board/api/preferences", json=form)
        assert response.status == 200
        actual = (await client.get("/board/api/preferences"))
        stored = (await actual.json())["preferences"]
    assert stored == form


async def test_the_preview_says_which_thresholds_apply_and_the_fidelity(db, alice):
    """Quarter, project 4: a rank is abstract until it reads as points, and
    the fidelity comes with every preview."""
    async with _client_with_finance(db, alice) as client:
        resp = await client.post("/board/api/preferences/preview",
                                 json=_form(threshold_mode="relative"))
        payload = await resp.json()
    assert resp.status == 200
    assert payload["thresholds"]["mode"] == "cold"   # fresh account: no rank yet
    assert payload["alert_threshold"] == payload["thresholds"]["alert"]
    assert payload["fidelity"]["rho"] is None
    assert payload["fidelity"]["after"] is None
