import json
from pathlib import Path

import pytest

from src.sources.eightfold import EightfoldSource

HERE = Path(__file__).parent / "fixtures"
JOBS = json.loads((HERE / "eightfold_jobs.json").read_text(encoding="utf-8"))
DETAIL = json.loads((HERE / "eightfold_detail.json").read_text(encoding="utf-8"))


def source(**kwargs):
    base = dict(host="explore.jobs.netflix.net", domain="netflix.com",
                theme="prestige", board="netflix")
    base.update(kwargs)
    return EightfoldSource(**base)


def test_parses_positions():
    assert len(source()._parse(JOBS["positions"])) == 3


def test_maps_listing_fields():
    job = source()._parse(JOBS["positions"])[0]

    assert job.source == "eightfold"
    assert job.company == "netflix"
    assert job.board == "netflix"
    assert job.title
    assert job.posted_at is not None


def test_the_listing_description_is_empty_and_not_trusted():
    """Eightfold declares job_description in the listing and leaves it empty.

    A parser that trusted it would produce postings that look complete and
    carry nothing, which is worse than a missing field.
    """
    job = source()._parse(JOBS["positions"])[0]

    assert job.description == ""


def test_positions_without_a_url_are_dropped():
    assert source()._parse([{"name": "Ghost"}]) == []


def test_remote_is_read_from_the_location():
    jobs = source()._parse(JOBS["positions"])

    assert any(j.remote for j in jobs)


@pytest.mark.asyncio
async def test_detail_fills_the_description(monkeypatch):
    src = source()
    job = src._parse(JOBS["positions"])[0]

    async def fake_get(url, timeout=30):
        assert url.endswith("?domain=netflix.com")
        return DETAIL

    monkeypatch.setattr(src, "_get_json", fake_get)
    await src._add_detail(job)

    assert len(job.description) > 1000
    assert "<" not in job.description


@pytest.mark.asyncio
async def test_a_locked_tenant_raises_instead_of_looking_empty(monkeypatch):
    """Microsoft answers HTTP 200 with a message and no positions.

    Left unhandled that reads as a board with nothing to offer, and the health
    report would call it healthy forever.
    """
    src = source(host="apply.careers.microsoft.com", domain="microsoft.com",
                 board="microsoft", search_terms=["data engineer"])

    async def locked(url, timeout=30):
        return {"message": "Not authorized for PCSX"}

    monkeypatch.setattr(src, "_get_json", locked)
    monkeypatch.setattr(src, "_polite_pause", _noop)

    with pytest.raises(RuntimeError, match="tenant may be locked"):
        await src.fetch()


@pytest.mark.asyncio
async def test_one_unreachable_detail_does_not_sink_the_tenant(monkeypatch):
    src = source()
    job = src._parse(JOBS["positions"])[0]

    async def boom(url, timeout=30):
        raise RuntimeError("HTTP 500")

    monkeypatch.setattr(src, "_get_json", boom)
    await src._add_detail(job)

    assert job.description == ""


@pytest.mark.asyncio
async def test_titles_in_scope_are_described_first(monkeypatch):
    src = source(search_terms=["data"],
                 title_filter=lambda t: t.startswith("Data Engineer (L5)"))
    described = []

    async def fake_get(url, timeout=30):
        if "/jobs/" in url and "start=" not in url:
            described.append(url)
            return DETAIL
        return JOBS

    monkeypatch.setattr(src, "_get_json", fake_get)
    monkeypatch.setattr(src, "_polite_pause", _noop)
    jobs = await src.fetch()

    wanted = next(j for j in jobs if j.title.startswith("Data Engineer (L5)"))
    assert described[0].split("/jobs/")[1].split("?")[0] in wanted.url


async def _noop(*args, **kwargs):
    return None


@pytest.mark.asyncio
async def test_a_tenant_closing_v2_falls_back_to_pcsx(monkeypatch):
    """Kering answers 403 on api/apply/v2 and serves positions on api/pcsx."""
    src = source(host="careers.kering.com", domain="kering.com", board="kering",
                 search_terms=["data engineer"])

    async def fake(url, timeout=30):
        if "/api/apply/v2/" in url:
            raise RuntimeError("HTTP 403")
        if "/api/pcsx/search" in url:
            return {"status": 200, "data": {"positions": [{
                "id": 1, "name": "KERING Data Engineer", "locations": ["Paris, France"],
                "postedTs": 1789516800, "workLocationOption": "onsite",
                "positionUrl": "/careers/job/1"}]}}
        if "/api/pcsx/position_details" in url:
            return {"status": 200, "data": {"jobDescription": "<p>Build the <b>data</b> platform.</p>"}}
        raise AssertionError(url)

    monkeypatch.setattr(src, "_get_json", fake)
    monkeypatch.setattr(src, "_polite_pause", _noop)
    jobs = await src.fetch()
    assert [j.title for j in jobs] == ["KERING Data Engineer"]
    assert jobs[0].url == "https://careers.kering.com/careers/job/1"
    assert jobs[0].country == "FR" and jobs[0].remote is False
    assert jobs[0].description == "Build the data platform." and not jobs[0].description_partial
