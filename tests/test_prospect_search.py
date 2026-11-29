import json

import pytest

from src.database import Database
from src.prospect_search import (
    ProspectQuery,
    ProspectSearchError,
    ProspectSearcher,
)


class FakeCompletions:
    def __init__(self, reply, usage=None):
        self.reply = reply
        self.usage = usage
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        reply, reported = self.reply, self.usage

        class Message:
            content = reply

        class Choice:
            message = Message()

        class Response:
            choices = [Choice()]
            usage = reported

        return Response()


class FakeOpenRouter:
    def __init__(self, reply, usage=None):
        completions = FakeCompletions(reply, usage)
        self.chat = type("Chat", (), {"completions": completions})()
        self.calls = completions.calls


def query(**overrides):
    values = {
        "lane": "cdi",
        "segment": "sport",
        "locations": "Rennes, Nantes, Bretagne, Pays de la Loire",
        "keywords": "data engineering",
        "limit": 5,
    }
    values.update(overrides)
    return ProspectQuery(**values)


async def test_search_uses_openrouter_web_tool_and_minimal_professional_context():
    fake = FakeOpenRouter('{"prospects": []}')

    await ProspectSearcher(fake, "model/search").search(query())

    call = fake.calls[0]
    assert call["model"] == "model/search"
    assert call["extra_body"]["tools"][0]["type"] == "openrouter:web_search"
    assert call["extra_body"]["max_tool_calls"] == 4
    assert call["extra_body"]["tools"][0]["parameters"]["max_uses"] == 3
    prompt = " ".join(message["content"] for message in call["messages"])
    assert "Rennes" in prompt
    assert "GCP/BigQuery" in prompt
    assert "CV" not in prompt


async def test_search_drops_unsourced_results_and_unsourced_contact():
    reply = json.dumps({"prospects": [
        {
            "name": "Stade Rennais FC", "city": "Rennes",
            "lane": "freelance", "segment": "music", "tier": "Passion",
            "priority": "P0", "reason": "Cellule data publique",
            "source_url": "https://example.test/stade-rennais",
            "confidence": "high", "contact_name": "Alice Martin",
            "contact_role": "Head of Data", "contact_kind": "manager",
            "public_email": "alice@example.test",
            "contact_source_url": None,
        },
        {
            "name": "Sans preuve", "reason": "Peut-etre pertinent",
            "source_url": "pas une url",
        },
    ]})

    candidates = await ProspectSearcher(
        FakeOpenRouter(reply), "model/search").search(query())

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate["lane"] == "cdi"
    assert candidate["segment"] == "sport"
    assert candidate["public_email"] is None
    assert candidate["contact_name"] is None


async def test_search_rejects_a_non_json_provider_response():
    searcher = ProspectSearcher(FakeOpenRouter("aucun JSON"), "model/search")

    with pytest.raises(ProspectSearchError):
        await searcher.search(query())


async def test_search_keeps_a_contact_with_a_public_source():
    reply = json.dumps({"prospects": [{
        "name": "FC Nantes", "city": "Nantes", "priority": "P0",
        "tier": "Passion", "reason": "Equipe data identifiee",
        "source_url": "https://example.test/fc-nantes",
        "confidence": "high", "contact_name": "Alice Martin",
        "contact_role": "Data Manager", "contact_kind": "manager",
        "linkedin_url": "https://linkedin.com/in/alice-martin",
        "public_email": "alice@example.test",
        "contact_source_url": "https://example.test/team/alice",
    }]})

    candidate = (await ProspectSearcher(
        FakeOpenRouter(reply), "model/search").search(query()))[0]

    assert candidate["contact_name"] == "Alice Martin"
    assert candidate["public_email"] == "alice@example.test"


class _Usage:
    def __init__(self, prompt_tokens, completion_tokens, cost=None):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        if cost is not None:
            self.cost = cost


def _usage_rows(db):
    with db._conn() as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT user_id, purpose, input_tokens, output_tokens, cost_eur"
            " FROM llm_usage")]


async def test_a_search_is_counted_against_the_account(tmp_path):
    db = Database(str(tmp_path / "p.db"))
    fake = FakeOpenRouter('{"prospects": []}', _Usage(1000, 500))
    searcher = ProspectSearcher(fake, "model/search", usage_db=db,
                                cost_eur=lambda model, i, o: (i + o) / 1e6)

    await searcher.search(query(), user_id=1)

    assert _usage_rows(db) == [(1, "prospect", 1000, 500, 0.0015)]


async def test_the_reported_charge_wins_it_carries_the_web_search_fees(tmp_path):
    db = Database(str(tmp_path / "p.db"))
    fake = FakeOpenRouter('{"prospects": []}', _Usage(1000, 500, cost=0.05))
    searcher = ProspectSearcher(fake, "model/search", usage_db=db,
                                cost_eur=lambda model, i, o: 0.001,
                                usd_to_eur=0.9)

    await searcher.search(query(), user_id=1)

    assert _usage_rows(db)[0][4] == pytest.approx(0.045)


async def test_an_unusable_answer_is_still_counted(tmp_path):
    db = Database(str(tmp_path / "p.db"))
    fake = FakeOpenRouter("not json", _Usage(10, 10))
    searcher = ProspectSearcher(fake, "model/search", usage_db=db)

    with pytest.raises(ProspectSearchError):
        await searcher.search(query(), user_id=1)

    assert len(_usage_rows(db)) == 1


def test_the_discovery_form_starts_from_the_readers_expectations():
    """Their zones as the area, their passions as the field and keywords,
    and no longer "Angers and Rennes" for every account."""
    from src.prospect_search import discovery_defaults
    from src.user_prefs import UserPreferences
    prefs = UserPreferences(
        zones=[{"place": "es:city:madrid", "radius_km": 30, "bonus": 10,
                "excluded": False},
               {"place": "fr:city:lyon", "radius_km": 0, "bonus": 0,
                "excluded": True}],
        passion_sectors={"jeu_video": 5, "musique": 4, "sante": 2, "autre": 1},
        contracts=["freelance"])

    d = discovery_defaults(prefs, "fr")

    assert d["locations"] == "Madrid (Espagne) + 30 km ; ouvert aux autres villes"
    assert d["segment"] == "music"
    assert d["segments"] == ["music"]
    assert d["keywords"] == "Jeu vidéo, Santé"
    assert d["lane"] == "freelance"


def test_without_zones_or_passions_the_area_is_left_to_the_reader():
    from src.prospect_search import discovery_defaults
    from src.user_prefs import UserPreferences

    d = discovery_defaults(UserPreferences(), "en")

    assert d["locations"] == ""
    assert d["segment"] == "data_tech"
    assert d["lane"] == "cdi"
