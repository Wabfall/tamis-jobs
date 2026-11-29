import pytest
from aiohttp.test_utils import TestClient, TestServer

from src import budget, llm_usage
from src.database import Database
from src.desk.api import add_routes
from src.prospect_search import ProspectSearchError
from tests.user_fixtures import app_as, make_user


@pytest.fixture
async def board(tmp_path):
    db = Database(str(tmp_path / "outreach-api.db"))
    app = app_as(db)
    add_routes(app, db)
    async with TestClient(TestServer(app)) as client:
        yield client, db


def account_json(**overrides):
    payload = {
        "name": "Stade Rennais FC",
        "city": "Rennes",
        "lane": "cdi",
        "segment": "sport",
        "tier": "Passion",
        "priority": "P0",
        "reason": "Pole analyse video et Data identifie",
        "source_url": "https://www.staderennais.com/organigramme",
        "verified_at": "2026-09-20T00:00:00+00:00",
    }
    payload.update(overrides)
    return payload


async def test_account_can_be_created_then_listed(board):
    client, _ = board

    created = await client.post("/board/api/outreach/accounts",
                                json=account_json())
    listed = await client.get("/board/api/outreach/accounts?lane=cdi&priority=P0")

    assert created.status == 201
    payload = await listed.json()
    assert payload["count"] == 1
    assert payload["accounts"][0]["name"] == "Stade Rennais FC"
    assert payload["accounts"][0]["status"] == "a_rechercher"


@pytest.mark.parametrize("field, value", [
    ("lane", "stage"),
    ("segment", "random"),
    ("priority", "urgent"),
    ("status", "envoye"),
])
async def test_closed_vocabularies_are_validated(board, field, value):
    client, _ = board
    body = account_json(**{field: value})

    response = await client.post("/board/api/outreach/accounts", json=body)

    assert response.status == 400


async def test_duplicate_account_returns_conflict(board):
    client, _ = board
    await client.post("/board/api/outreach/accounts", json=account_json())

    response = await client.post("/board/api/outreach/accounts",
                                 json=account_json(name=" STADE RENNAIS FC "))

    assert response.status == 409


async def test_contacted_account_requires_a_planned_next_action(board):
    client, _ = board
    created = await (await client.post(
        "/board/api/outreach/accounts", json=account_json())).json()

    response = await client.patch(
        f"/board/api/outreach/accounts/{created['id']}",
        json={"status": "contacte"},
    )

    assert response.status == 400
    assert "prochaine action" in await response.text()


async def test_contact_and_planned_action_make_account_actionable(board):
    client, _ = board
    account = await (await client.post(
        "/board/api/outreach/accounts", json=account_json())).json()
    contact_response = await client.post(
        f"/board/api/outreach/accounts/{account['id']}/contacts",
        json={
            "full_name": "Quentin Hequet",
            "role": "Responsable pole analyse video et Data",
            "contact_kind": "manager",
            "linkedin_url": "https://fr.linkedin.com/in/quentin-hequet",
            "source_url": "https://www.staderennais.com/organigramme",
            "verified_at": "2026-09-20T00:00:00+00:00",
        },
    )
    contact = await contact_response.json()
    action_response = await client.post(
        f"/board/api/outreach/accounts/{account['id']}/actions",
        json={
            "contact_id": contact["id"],
            "action_type": "linkedin_message",
            "state": "planned",
            "due_at": "2026-09-24T09:00:00+00:00",
        },
    )

    assert contact_response.status == 201
    assert action_response.status == 201
    updated = await client.patch(
        f"/board/api/outreach/accounts/{account['id']}",
        json={"status": "contacte"},
    )
    assert updated.status == 200

    detail = await (await client.get(
        f"/board/api/outreach/accounts/{account['id']}")).json()
    assert detail["contacts"][0]["full_name"] == "Quentin Hequet"
    assert detail["next_action_at"] == "2026-09-24T09:00:00+00:00"


async def test_planned_action_requires_a_due_date(board):
    client, _ = board
    account = await (await client.post(
        "/board/api/outreach/accounts", json=account_json())).json()

    response = await client.post(
        f"/board/api/outreach/accounts/{account['id']}/actions",
        json={"action_type": "email", "state": "planned"},
    )

    assert response.status == 400


async def test_unknown_account_is_404(board):
    client, _ = board

    assert (await client.get("/board/api/outreach/accounts/99999")).status == 404
    assert (await client.post(
        "/board/api/outreach/accounts/99999/contacts",
        json={"full_name": "Personne", "contact_kind": "peer"},
    )).status == 404


async def test_the_outreach_page_and_its_script_are_served(board):
    page = await client_get(board, "/board/prospection")
    trailing = await client_get(board, "/board/prospection/")
    script = await client_get(board, "/board/prospection.js")

    assert page.status == 200
    assert trailing.status == 200
    page_text = await page.text()
    assert "prospection.js" in page_text
    assert "Trouver des prospects" in page_text
    assert "jamais ton profil complet" in page_text
    assert script.status == 200
    assert script.content_type == "application/javascript"


async def client_get(board, path):
    client, _ = board
    return await client.get(path)


class FakeProspectSearcher:
    def __init__(self, candidates=None, error=None):
        self.candidates = candidates or []
        self.error = error
        self.queries = []
        self.user_ids = []

    async def search(self, query, *, user_id=None):
        self.queries.append(query)
        self.user_ids.append(user_id)
        if self.error:
            raise self.error
        return [dict(candidate) for candidate in self.candidates]


async def discovery_client(tmp_path, searcher=None):
    db = Database(str(tmp_path / "discovery-api.db"))
    app = app_as(db)
    add_routes(app, db, searcher)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client, db


def discovery_json(**overrides):
    payload = {
        "lane": "cdi", "segment": "sport",
        "locations": "Nantes, Rennes, Brest, Lorient, Angers",
        "keywords": "data engineering, analytics", "limit": 6,
    }
    payload.update(overrides)
    return payload


@pytest.mark.parametrize("field, value", [
    ("lane", "stage"), ("segment", "cinema"), ("locations", ""),
    ("limit", 0), ("limit", 11), ("limit", True),
])
async def test_discovery_validates_criteria(tmp_path, field, value):
    client, _ = await discovery_client(tmp_path, FakeProspectSearcher())
    try:
        response = await client.post(
            "/board/api/outreach/discover",
            json=discovery_json(**{field: value}),
        )
        assert response.status == 400
    finally:
        await client.close()


async def test_discovery_is_a_preview_and_marks_existing_accounts(tmp_path):
    candidate = account_json()
    candidate.update({
        "confidence": "high", "contact_name": "Quentin Hequet",
        "contact_role": "Responsable Data", "contact_kind": "manager",
        "linkedin_url": "https://linkedin.com/in/quentin",
        "public_email": None, "contact_source_url": None,
    })
    candidate.pop("verified_at")
    searcher = FakeProspectSearcher([candidate])
    client, db = await discovery_client(tmp_path, searcher)
    try:
        first = await client.post(
            "/board/api/outreach/discover", json=discovery_json())
        first_body = await first.json()
        assert first.status == 200
        assert first_body["candidates"][0]["existing_account_id"] is None
        assert db.list_outreach_accounts(user_id=1) == []

        existing = db.create_outreach_account(**account_json(), user_id=1)
        second = await client.post(
            "/board/api/outreach/discover", json=discovery_json())
        second_body = await second.json()
        assert second_body["candidates"][0]["existing_account_id"] == existing["id"]
        assert searcher.queries[0].locations.startswith("Nantes")
    finally:
        await client.close()


async def test_discovery_requires_configuration(tmp_path):
    client, _ = await discovery_client(tmp_path)
    try:
        response = await client.post(
            "/board/api/outreach/discover", json=discovery_json())
        assert response.status == 503
    finally:
        await client.close()


async def test_discovery_turns_provider_failure_into_bad_gateway(tmp_path):
    error = ProspectSearchError("recherche indisponible")
    client, _ = await discovery_client(tmp_path, FakeProspectSearcher(error=error))
    try:
        response = await client.post(
            "/board/api/outreach/discover", json=discovery_json())
        assert response.status == 502
    finally:
        await client.close()


async def test_discovery_charges_the_account_that_searches(tmp_path):
    searcher = FakeProspectSearcher()
    client, _ = await discovery_client(tmp_path, searcher)
    try:
        response = await client.post(
            "/board/api/outreach/discover", json=discovery_json())
        assert response.status == 200
        assert searcher.user_ids == [1]
    finally:
        await client.close()


async def test_discovery_stops_at_the_monthly_cap(tmp_path):
    searcher = FakeProspectSearcher()
    client, db = await discovery_client(tmp_path, searcher)
    # The installation's global cap: read live, it stops every account.
    llm_usage.set_global_cap(db, 0.5)
    llm_usage.record(db, user_id=1, purpose="refine", input_tokens=0,
                     output_tokens=0, cost_eur=0.5)
    try:
        response = await client.post(
            "/board/api/outreach/discover", json=discovery_json())
        assert response.status == 402
        assert searcher.queries == []
    finally:
        await client.close()


async def test_discovery_is_rate_limited_per_hour(tmp_path):
    searcher = FakeProspectSearcher()
    client, db = await discovery_client(tmp_path, searcher)
    for _ in range(budget.HOURLY_LIMITS["prospect"]):
        llm_usage.record(db, user_id=1, purpose="prospect", input_tokens=0,
                         output_tokens=0, cost_eur=0.0)
    try:
        response = await client.post(
            "/board/api/outreach/discover", json=discovery_json())
        assert response.status == 429
        assert searcher.queries == []
    finally:
        await client.close()


# --- HTTP isolation (Task 10 review) -----------------------------------------
#
# The tests in `test_outreach_database.py` check `Database`; these check the
# handlers themselves -- the confidentiality guarantee lives there too (which
# `user_id` is passed), and nothing so far pinned that it holds on the HTTP
# side rather than through `Database`'s redundancy alone.

async def _two_users_clients(db):
    """Two HTTP clients on the same database, one per user."""
    b = make_user(db)
    app_a = app_as(db, 1)
    add_routes(app_a, db)
    client_a = TestClient(TestServer(app_a))
    await client_a.start_server()
    app_b = app_as(db, b.id)
    add_routes(app_b, db)
    client_b = TestClient(TestServer(app_b))
    await client_b.start_server()
    return client_a, client_b, b


async def test_b_gets_404_not_403_on_every_route_of_a(tmp_path):
    """Same text as a non-existent id: anti-enumeration must not let one tell
    "exists but not yours" from "does not exist"."""
    db = Database(str(tmp_path / "cloison-404.db"))
    client_a, client_b, _ = await _two_users_clients(db)
    try:
        account = await (await client_a.post(
            "/board/api/outreach/accounts", json=account_json())).json()
        account_id = account["id"]
        action = await (await client_a.post(
            f"/board/api/outreach/accounts/{account_id}/actions",
            json={"action_type": "email", "state": "planned",
                  "due_at": "2030-01-01T09:00:00+00:00"})).json()
        action_id = action["id"]
        missing_account, missing_action = 999999, 999999

        cases = [
            ("get", f"/board/api/outreach/accounts/{account_id}", None,
             f"/board/api/outreach/accounts/{missing_account}"),
            ("patch", f"/board/api/outreach/accounts/{account_id}",
             {"priority": "P2"},
             f"/board/api/outreach/accounts/{missing_account}"),
            ("post", f"/board/api/outreach/accounts/{account_id}/contacts",
             {"full_name": "Intrus", "contact_kind": "peer"},
             f"/board/api/outreach/accounts/{missing_account}/contacts"),
            ("post", f"/board/api/outreach/accounts/{account_id}/actions",
             {"action_type": "email", "state": "planned",
              "due_at": "2030-01-01T09:00:00+00:00"},
             f"/board/api/outreach/accounts/{missing_account}/actions"),
            ("patch", f"/board/api/outreach/actions/{action_id}",
             {"note": "x"}, f"/board/api/outreach/actions/{missing_action}"),
        ]
        for method, owned_path, body, missing_path in cases:
            call = getattr(client_b, method)
            if body is None:
                owned = await call(owned_path)
                missing = await call(missing_path)
            else:
                owned = await call(owned_path, json=body)
                missing = await call(missing_path, json=body)
            assert owned.status == 404, f"{method} {owned_path}"
            assert missing.status == 404, f"{method} {missing_path}"
            assert await owned.text() == await missing.text(), \
                f"{method} {owned_path} : texte different de l'inconnu"
    finally:
        await client_a.close()
        await client_b.close()


async def test_b_may_track_the_same_linkedin_profile_as_a(tmp_path):
    """The trap named by the plan (global uniqueness of `linkedin_url`) had no
    HTTP test: only `Database` was covered."""
    db = Database(str(tmp_path / "cloison-linkedin.db"))
    client_a, client_b, _ = await _two_users_clients(db)
    try:
        account_a = await (await client_a.post(
            "/board/api/outreach/accounts", json=account_json())).json()
        contact_body = {"full_name": "Camille", "contact_kind": "peer",
                        "linkedin_url": "https://www.linkedin.com/in/camille"}
        first = await client_a.post(
            f"/board/api/outreach/accounts/{account_a['id']}/contacts",
            json=contact_body)
        assert first.status == 201

        account_b = await (await client_b.post(
            "/board/api/outreach/accounts", json=account_json())).json()
        second = await client_b.post(
            f"/board/api/outreach/accounts/{account_b['id']}/contacts",
            json=contact_body)

        assert second.status == 201
    finally:
        await client_a.close()
        await client_b.close()


async def test_b_may_create_an_account_with_the_same_identity_as_a(tmp_path):
    """The identity index (`name`, `city`) also moved to `user_id`: two users
    can each track the same company."""
    db = Database(str(tmp_path / "cloison-identite.db"))
    client_a, client_b, _ = await _two_users_clients(db)
    try:
        created_a = await client_a.post(
            "/board/api/outreach/accounts", json=account_json())
        created_b = await client_b.post(
            "/board/api/outreach/accounts", json=account_json())

        assert created_a.status == 201
        assert created_b.status == 201
    finally:
        await client_a.close()
        await client_b.close()


async def test_the_discovery_defaults_are_the_readers(board):
    from src import user_prefs
    from src.users import OWNER_USER_ID
    client, db = board
    user_prefs.save(db, OWNER_USER_ID, user_prefs.UserPreferences(
        zones=[{"place": "fr:city:angers", "radius_km": 0, "bonus": 10,
                "excluded": False}],
        passion_sectors={"sport": 5}))

    resp = await client.get("/board/api/outreach/discover/defaults")

    assert resp.status == 200
    body = await resp.json()
    assert body["segment"] == "sport"
    assert body["locations"].startswith("Angers (49)")
