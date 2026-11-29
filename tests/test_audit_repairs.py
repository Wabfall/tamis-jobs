"""The repairs from the 2026-09-10 audit, each guarded by its real case.

Each test cites the measurement that motivated it: without it, these rules
would loosen at the first refactor without anything signalling it.
"""

import pytest

from src.database import RETRYABLE_REASONS, Database
from src.geo import city_key, normalise_country
from src.main import _awaiting_description
from src.sources.francetravail import FranceTravailSource
from tests.conftest import make_job, make_query


class TestCountryAliases:
    def test_uk_is_normalised_to_gb(self):
        """Measured on 2026-09-10: 8 British jobs rejected as foreign country.
        "UK" is not an ISO code — it is "GB" — but Ashby and SmartRecruiters
        copy it as is from the employer's reference data."""
        assert normalise_country("UK") == "GB"
        assert normalise_country("uk") == "GB"

    def test_an_ordinary_code_passes_through(self):
        assert normalise_country("fr") == "FR"

    def test_an_alpha3_code_is_understood(self):
        assert normalise_country("FRA") == "FR"

    def test_a_full_name_is_understood(self):
        assert normalise_country("United Kingdom") == "GB"

    def test_nothing_stays_nothing(self):
        assert normalise_country(None) is None
        assert normalise_country("") is None


class TestCityAliases:
    """A suburban town shares its city's housing market.

    Measured on 2026-09-10 on Free-Work and Welcome to the Jungle: only 204 of
    the 456 kept jobs fell on a city known to `finance.cities`. The others lost
    the money axis — not because the salary was missing, but because
    "Courbevoie" was not "Paris".
    """

    @pytest.mark.parametrize("commune", [
        "Courbevoie", "Levallois-Perret", "Boulogne-Billancourt",
        "Île-de-France", "Saint-Ouen", "La Défense",
    ])
    def test_the_paris_region_resolves_to_paris(self, commune):
        assert city_key(commune) == "paris"

    @pytest.mark.parametrize("commune, city", [
        ("Villeurbanne", "lyon"), ("Bègles", "bordeaux"),
        ("Blagnac", "toulouse"), ("Villeneuve-d'Ascq", "lille"),
        ("Sophia Antipolis", "nice"),
    ])
    def test_other_suburbs_resolve_to_their_city(self, commune, city):
        assert city_key(commune) == city

    def test_hyphens_and_spaces_find_the_same_alias(self):
        """Sources write both forms; both must work."""
        assert city_key("Ile-de-France") == city_key("Ile de France") == "paris"

    def test_a_city_that_is_its_own_market_is_left_alone(self):
        assert city_key("Aix-en-Provence") == "aix-en-provence"
        assert city_key("Nantes") == "nantes"


async def _noop(*args, **kwargs):
    return None


class TestFranceTravailPagination:
    @pytest.mark.asyncio
    async def test_it_walks_past_the_first_page(self, monkeypatch):
        """"Exhaustive over France" meant "the first 150 by relevance": an ad
        published yesterday stayed invisible."""
        source = FranceTravailSource(client_id="a", client_secret="b",
                                     queries=[make_query("francetravail")],
                                     max_pages=3)
        pages = []

        async def token():
            return "tok"

        async def search(tok, term, page=0):
            pages.append(page)
            # Two full pages, then a short one that stops the walk.
            size = 150 if page < 2 else 3
            return {"resultats": [
                {"id": f"{page}-{i}", "intitule": "Data Engineer",
                 "lieuTravail": {"libelle": "44 - NANTES"},
                 "entreprise": {"nom": "X"}, "origineOffre": {}}
                for i in range(size)
            ]}

        monkeypatch.setattr(source, "_token", token)
        monkeypatch.setattr(source, "_search", search)
        monkeypatch.setattr(source, "_polite_pause", _noop)

        jobs = await source.fetch()

        assert pages == [0, 1, 2]
        assert len(jobs) == 303

    @pytest.mark.asyncio
    async def test_the_query_asks_for_the_newest_first(self, monkeypatch):
        """Without `sort=1`, the API sorts by relevance — the opposite of a
        watch."""
        source = FranceTravailSource(client_id="a", client_secret="b")
        seen = {}

        class FakeResponse:
            status = 200

            async def json(self, content_type=None):
                return {"resultats": []}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        class FakeSession:
            def get(self, url, headers=None, params=None):
                seen.update(params)
                return FakeResponse()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: FakeSession())

        await source._search("tok", make_query("francetravail"), page=1)

        assert seen["sort"] == "1"
        assert seen["range"] == "150-299"
        assert seen["motsCles"] == "data engineer"
        assert "departement" not in seen

        # An account "only these zones": its departments.
        await source._search("tok", make_query("francetravail",
                                               depts=("44", "49")), page=0)
        assert seen["departement"] == "44,49"


class TestDescriptionIsNotFrozen:
    def test_a_missing_description_is_retryable(self):
        """`save` is an INSERT OR IGNORE and the cycle tests `exists` before
        filtering: a score set on an empty description stayed frozen forever,
        even once the ad was available."""
        assert "no_description" in RETRYABLE_REASONS

    def test_a_two_call_ats_without_its_detail_waits(self):
        job = make_job(source="workday", description="")
        job.description_partial = True
        assert _awaiting_description(job)

    def test_a_source_that_never_publishes_one_is_scored_anyway(self):
        """SuccessFactors serves no description: blocking it would lose the
        whole source, while the model is warned."""
        job = make_job(source="successfactors", description="")
        job.description_partial = True
        assert not _awaiting_description(job)

    def test_a_described_posting_goes_straight_to_the_model(self):
        assert not _awaiting_description(make_job(source="workday"))


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "jobs.db"))


class TestDigestBacklog:
    def test_what_does_not_fit_today_comes_back_tomorrow(self, db):
        """The 24 h window silently dropped the surplus: measured on
        2026-09-10, Greenhouse and Ashby alone produce ~36 kept jobs per week,
        and the digest shows five a day."""
        for i in range(8):
            db.save(make_job(url=f"https://x/{i}", score=60 + i), filter_reason=None)

        first = db.get_digest_candidates(threshold=55)
        assert len(first) == 8

        db.mark_digested([job.id for job in first[:5]])
        rest = db.get_digest_candidates(threshold=55)

        assert len(rest) == 3
        assert all(job.score < 65 for job in rest)

    def test_an_undelivered_digest_keeps_its_stock(self, db):
        """Marking before sending would consume a job never shown."""
        db.save(make_job(url="https://x/1", score=80), filter_reason=None)
        db.mark_digested([])
        assert len(db.get_digest_candidates(threshold=55)) == 1


class TestApplicationPipeline:
    def test_a_candidacy_moves_through_its_states(self, db):
        job = make_job(url="https://x/1", score=80)
        db.save(job, filter_reason=None)

        db.set_application_status(job.id, "sent", user_id=1)
        assert db.get_application_status(job.id, user_id=1) == "sent"

        pipeline = db.get_pipeline(user_id=1)
        assert len(pipeline) == 1
        assert pipeline[0][1] == "sent"

    def test_regenerating_a_letter_does_not_undo_the_progress(self, db):
        """The only place where progress could be lost silently."""
        job = make_job(url="https://x/1", score=80)
        db.save(job, filter_reason=None)
        db.set_application_status(job.id, "sent", user_id=1)

        db.record_application(job.id, "data/letters/x.md", user_id=1)

        assert db.get_application_status(job.id, user_id=1) == "sent"

    def test_an_unknown_status_is_refused(self, db):
        with pytest.raises(ValueError):
            db.set_application_status("whatever", "peut-etre", user_id=1)


class TestTierSurvivesStorage:
    def test_the_rating_is_written_and_read_back(self, db):
        job = make_job(url="https://x/1", tier="S", contract="contractor")
        db.save(job, filter_reason=None)
        stored = db.get_by_id(job.id)
        assert stored.tier == "S"
        assert stored.contract == "contractor"

    def test_an_entry_without_a_rating_defaults_to_neutral(self, db):
        job = make_job(url="https://x/2")
        db.save(job, filter_reason=None)
        assert db.get_by_id(job.id).tier == "C"
