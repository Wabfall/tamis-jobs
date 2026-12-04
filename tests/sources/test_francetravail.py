import pytest

from src.sources.francetravail import FranceTravailSource
from tests.conftest import make_query

# Response shape reconstructed from the API's public documentation. IT HAS NOT
# BEEN CHECKED AGAINST A REAL RESPONSE: without OAuth credentials, nobody has
# seen one. These tests guarantee the adapter's behaviour, not the schema's
# accuracy — to be revisited as soon as the first token exists.
SEARCH = {
    "resultats": [
        {
            "id": "196XZJT",
            "intitule": "Data Engineer (H/F)",
            "description": "Vous rejoignez l'equipe data.",
            "dateCreation": "2026-09-01T09:12:00.000Z",
            "lieuTravail": {"libelle": "44 - NANTES"},
            "entreprise": {"nom": "ACME"},
            "salaire": {"libelle": "Annuel de 45000.0 Euros a 55000.0 Euros"},
            "origineOffre": {
                "urlOrigine": "https://candidat.francetravail.fr/offres/recherche/detail/196XZJT"
            },
        },
        {
            "id": "196XZJU",
            "intitule": "Ingenieur Donnees",
            "description": "Pipelines.",
            "dateCreation": "2026-09-02T09:12:00.000Z",
            "lieuTravail": {"libelle": "75 - PARIS"},
            "entreprise": {},
            "salaire": {},
        },
    ]
}


def test_is_not_configured_without_credentials(monkeypatch):
    monkeypatch.delenv("FRANCE_TRAVAIL_CLIENT_ID", raising=False)
    monkeypatch.delenv("FRANCE_TRAVAIL_CLIENT_SECRET", raising=False)

    assert FranceTravailSource().configured is False


def test_is_configured_from_the_environment(monkeypatch):
    monkeypatch.setenv("FRANCE_TRAVAIL_CLIENT_ID", "id")
    monkeypatch.setenv("FRANCE_TRAVAIL_CLIENT_SECRET", "secret")

    assert FranceTravailSource().configured is True


@pytest.mark.asyncio
async def test_fetching_without_credentials_says_so(monkeypatch):
    """The message must name the missing secrets, not fail obscurely."""
    monkeypatch.delenv("FRANCE_TRAVAIL_CLIENT_ID", raising=False)
    monkeypatch.delenv("FRANCE_TRAVAIL_CLIENT_SECRET", raising=False)

    with pytest.raises(RuntimeError, match="FRANCE_TRAVAIL_CLIENT_ID"):
        await FranceTravailSource().fetch()


def test_parses_results():
    assert len(FranceTravailSource(client_id="a", client_secret="b")._parse(SEARCH)) == 2


def test_country_is_france_by_construction():
    """The API only serves France, and "44 - NANTES" would defeat inference."""
    jobs = FranceTravailSource(client_id="a", client_secret="b")._parse(SEARCH)

    assert all(j.country == "FR" for j in jobs)


def test_maps_fields():
    job = FranceTravailSource(client_id="a", client_secret="b")._parse(SEARCH)[0]

    assert job.source == "francetravail"
    assert job.title == "Data Engineer (H/F)"
    assert job.company == "ACME"
    assert job.location == "44 - NANTES"
    assert job.posted_at is not None


def test_the_pay_line_reaches_the_description():
    """France Travail states pay in free text, and it is the only mention."""
    job = FranceTravailSource(client_id="a", client_secret="b")._parse(SEARCH)[0]

    assert "45000.0 Euros" in job.description


def test_a_confidential_employer_is_empty_not_invented():
    job = FranceTravailSource(client_id="a", client_secret="b")._parse(SEARCH)[1]

    assert job.company == ""


def test_falls_back_to_the_candidate_url_when_origin_is_absent():
    job = FranceTravailSource(client_id="a", client_secret="b")._parse(SEARCH)[1]

    assert job.url.endswith("/196XZJU")


def test_results_without_an_id_are_dropped():
    src = FranceTravailSource(client_id="a", client_secret="b")

    assert src._parse({"resultats": [{"intitule": "Ghost"}]}) == []


def test_an_empty_payload_yields_nothing():
    src = FranceTravailSource(client_id="a", client_secret="b")

    assert src._parse({}) == []


@pytest.mark.asyncio
async def test_a_204_is_no_results_not_a_failure(monkeypatch):
    """The API answers 204 for a valid search that matched nothing."""
    src = FranceTravailSource(client_id="a", client_secret="b",
                              queries=[make_query("francetravail")])

    async def token():
        return "tok"

    async def empty(tok, term, page=0):
        return {}

    monkeypatch.setattr(src, "_token", token)
    monkeypatch.setattr(src, "_search", empty)
    monkeypatch.setattr(src, "_polite_pause", _noop)

    assert await src.fetch() == []


@pytest.mark.asyncio
async def test_every_term_failing_raises(monkeypatch):
    src = FranceTravailSource(client_id="a", client_secret="b",
                              queries=[make_query("francetravail")])

    async def token():
        return "tok"

    async def boom(tok, term, page=0):
        raise RuntimeError("HTTP 500")

    monkeypatch.setattr(src, "_token", token)
    monkeypatch.setattr(src, "_search", boom)
    monkeypatch.setattr(src, "_polite_pause", _noop)

    with pytest.raises(RuntimeError, match="every search term failed"):
        await src.fetch()


async def _noop(*args, **kwargs):
    return None


class _FakeResponse:
    def __init__(self, status, payload=None, text=""):
        self.status = status
        self._payload = payload or {}
        self._text = text

    async def json(self, content_type=None):
        return self._payload

    async def text(self):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _FakeSession:
    """Returns the given responses, and keeps every body sent."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.bodies = []

    def post(self, url, data=None):
        self.bodies.append(data)
        return self._responses.pop(0)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _with_session(monkeypatch, session):
    import aiohttp
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: session)


@pytest.mark.asyncio
async def test_one_attempt_is_enough_when_the_first_scope_passes(monkeypatch):
    session = _FakeSession([_FakeResponse(200, {"access_token": "tok"})])
    _with_session(monkeypatch, session)
    src = FranceTravailSource(client_id="abc", client_secret="s")

    assert await src._token() == "tok"
    assert len(session.bodies) == 1, "une seule tentative quand la premiere passe"


@pytest.mark.asyncio
async def test_a_refused_scope_is_retried_with_the_application_prefix(monkeypatch):
    """France Travail long required "application_<client_id>" before the scope,
    and the documentation changed over the migrations. Rather than betting on
    one form, we try the second when the first is refused."""
    session = _FakeSession([
        _FakeResponse(400, text="invalid_scope"),
        _FakeResponse(200, {"access_token": "tok"}),
    ])
    _with_session(monkeypatch, session)
    src = FranceTravailSource(client_id="abc", client_secret="s")

    assert await src._token() == "tok"
    assert session.bodies[1]["scope"] == (
        "application_abc api_offresdemploiv2 o2dsoffre"
    )


@pytest.mark.asyncio
async def test_both_scopes_failing_says_what_the_api_answered(monkeypatch):
    """A bare "HTTP 400" helps nobody fix their credentials."""
    session = _FakeSession([
        _FakeResponse(400, text="invalid_client"),
        _FakeResponse(400, text="invalid_client"),
    ])
    _with_session(monkeypatch, session)
    src = FranceTravailSource(client_id="abc", client_secret="s")

    with pytest.raises(RuntimeError, match="invalid_client"):
        await src._token()


@pytest.mark.asyncio
async def test_the_token_carries_the_scope_the_search_endpoint_requires(monkeypatch):
    """`api_offresdemploiv2` alone gets a token, then gets refused.

    Measured on 2026-09-18 against the real API, once subscribed: the token is
    granted in both cases, but /offres/search returns 403 with
    `api_offresdemploiv2` alone and 206 with "o2dsoffre" added. A granted scope
    therefore does not prove it opens the endpoint, and that is what made the
    outage unreadable.
    """
    session = _FakeSession([_FakeResponse(200, {"access_token": "tok"})])
    _with_session(monkeypatch, session)
    src = FranceTravailSource(client_id="abc", client_secret="s")

    await src._token()

    assert session.bodies[0]["scope"] == "api_offresdemploiv2 o2dsoffre"


def _offer(**fields):
    entry = {"id": "1", "intitule": "Data Analyst (H/F)", "lieuTravail": {},
             "entreprise": {}, "salaire": {}}
    entry.update(fields)
    return FranceTravailSource(client_id="a", client_secret="b")._parse(
        {"resultats": [entry]})[0]


def test_a_freelance_title_is_a_mission():
    """Users audit 2026-11-30: "… - Freelance (H/F)" was filed as permanent."""
    assert _offer(intitule="WOLD I Analytics engineer - Freelance (H/F)").contract == "contractor"


def test_the_liberal_contract_type_is_a_mission():
    assert _offer(typeContrat="LIB").contract == "contractor"


def test_an_ordinary_offer_stays_permanent():
    assert _offer(typeContrat="CDI").contract == "permanent"
