import json
from pathlib import Path

import pytest

from src.sources.successfactors import SuccessFactorsSource

HERE = Path(__file__).parent / "fixtures"
SEARCH = json.loads((HERE / "successfactors_jobs.json").read_text(encoding="utf-8"))
RESULTS = SEARCH["jobSearchResult"]


def source(**kwargs):
    base = dict(host="jobs.worldline.com", theme="data", board="worldline")
    base.update(kwargs)
    return SuccessFactorsSource(**base)


def test_parses_results():
    assert len(source()._parse(RESULTS)) == len(RESULTS)


def test_maps_fields():
    job = source()._parse(RESULTS)[0]

    assert job.source == "successfactors"
    assert job.board == "worldline"
    assert job.url.startswith("https://jobs.worldline.com/job/")


def test_the_country_is_split_off_the_location():
    """jobLocationShort reads "France-Puteaux ", country first."""
    job = source()._parse([{"response": {
        "id": "1", "unifiedStandardTitle": "Data Engineer",
        "jobLocationShort": ["France-Puteaux "],
    }}])[0]

    assert job.country == "FR"
    assert job.location == "Puteaux"


def test_extra_sites_are_recorded_rather_than_dropped():
    job = source()._parse([{"response": {
        "id": "1", "unifiedStandardTitle": "Data Engineer",
        "jobLocationShort": ["France-Blois ", "France-Lyon "],
    }}])[0]

    assert job.location == "Blois"
    assert job.also_in == ["France-Lyon"]


def test_every_posting_is_marked_partial():
    """No endpoint serves a description, so the model is judging a title."""
    assert all(j.description_partial for j in source()._parse(RESULTS))
    assert all(j.description == "" for j in source()._parse(RESULTS))


def test_the_day_first_date_is_parsed():
    job = source()._parse([{"response": {
        "id": "1", "unifiedStandardTitle": "T", "unifiedStandardStart": "21/08/2026",
    }}])[0]

    assert (job.posted_at.day, job.posted_at.month) == (21, 8)


def test_an_unparsable_date_is_none():
    job = source()._parse([{"response": {
        "id": "1", "unifiedStandardTitle": "T", "unifiedStandardStart": "hier",
    }}])[0]

    assert job.posted_at is None


def test_entries_without_an_id_are_dropped():
    assert source()._parse([{"response": {"unifiedStandardTitle": "Ghost"}}]) == []


@pytest.mark.asyncio
async def test_the_locale_is_always_sent(monkeypatch):
    """The endpoint answers 400 "locale cannot be null" without it."""
    src = source(search_terms=["data engineer"])
    sent = []

    async def capture(url, payload, timeout=30):
        sent.append(payload)
        return SEARCH

    monkeypatch.setattr(src, "_post_json", capture)
    monkeypatch.setattr(src, "_polite_pause", _noop)
    await src.fetch()

    assert sent[0]["locale"] == "fr_FR"


@pytest.mark.asyncio
async def test_a_closed_tenant_raises(monkeypatch):
    """OVHcloud answers 401 on the very same path: closed, not broken."""
    src = source(search_terms=["data engineer"])

    async def unauthorised(url, payload, timeout=30):
        raise RuntimeError("HTTP 401")

    monkeypatch.setattr(src, "_post_json", unauthorised)
    monkeypatch.setattr(src, "_polite_pause", _noop)

    with pytest.raises(RuntimeError, match="tenant may be closed"):
        await src.fetch()


async def _noop(*args, **kwargs):
    return None
