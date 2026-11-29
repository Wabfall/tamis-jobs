import json
from pathlib import Path

import pytest

from src.sources.phenom import PhenomSource, _jobs_in

HERE = Path(__file__).parent / "fixtures"
SEARCH = json.loads((HERE / "phenom_search.json").read_text(encoding="utf-8"))
JOBS = SEARCH["ddoResults"]["eagerLoadRefineSearch"]["data"]["jobs"]


def source(**kwargs):
    base = dict(host="orange.jobs", path="gb/en", theme="data", board="orange")
    base.update(kwargs)
    return PhenomSource(**base)


def test_finds_the_jobs_in_the_page_model():
    assert len(_jobs_in(SEARCH)) == len(JOBS)


def test_survives_a_reshuffle_of_the_page_model():
    """The path is a page-builder's internal shape, not a published contract.

    Hardcoding it means a rename one level up returns an empty board and
    nothing says why.
    """
    moved = {"ddoResults": {"someOtherWidget": {"data": {"jobs": JOBS}}}}

    assert len(_jobs_in(moved)) == len(JOBS)


def test_an_unrecognisable_payload_yields_nothing():
    assert _jobs_in({"ddoResults": {}}) == []
    assert _jobs_in({}) == []


def test_maps_fields():
    job = source()._parse(JOBS)[0]

    assert job.source == "phenom"
    assert job.board == "orange"
    assert job.title
    assert job.url.startswith("http")
    assert job.posted_at is not None


def test_the_country_name_becomes_a_code():
    """Phenom sends FRANCE, the database and the filters speak FR."""
    job = source()._parse([dict(JOBS[0], country="FRANCE")])[0]

    assert job.country == "FR"


def test_an_unknown_country_is_none_not_a_guess():
    job = source()._parse([dict(JOBS[0], country="ATLANTIS")])[0]

    assert job.country is None


def test_every_posting_is_marked_partial():
    """Only a teaser is served; the model must not fill in the rest itself."""
    assert all(j.description_partial for j in source()._parse(JOBS))


def test_entries_without_an_apply_url_are_dropped():
    assert source()._parse([{"title": "Ghost"}]) == []


@pytest.mark.asyncio
async def test_pagination_stops_on_a_short_page(monkeypatch):
    src = source(search_terms=["data engineer"])
    seen = []

    async def one_short_page(url, timeout=30):
        seen.append(url)
        return SEARCH

    monkeypatch.setattr(src, "_get_json", one_short_page)
    monkeypatch.setattr(src, "_polite_pause", _noop)
    await src.fetch()

    assert len(seen) == 1
    assert "format=json" in seen[0]


@pytest.mark.asyncio
async def test_every_term_failing_raises(monkeypatch):
    src = source(search_terms=["data engineer"])

    async def boom(url, timeout=30):
        raise RuntimeError("HTTP 500")

    monkeypatch.setattr(src, "_get_json", boom)
    monkeypatch.setattr(src, "_polite_pause", _noop)

    with pytest.raises(RuntimeError, match="every search term failed"):
        await src.fetch()


async def _noop(*args, **kwargs):
    return None
