import json
from pathlib import Path

import pytest

from src.sources.workday import WorkdaySource

HERE = Path(__file__).parent / "fixtures"
LIST = json.loads((HERE / "workday_list.json").read_text(encoding="utf-8"))
DETAIL = json.loads((HERE / "workday_detail.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _no_pacing(monkeypatch):
    from src.sources import workday
    monkeypatch.setattr(workday, "_MIN_INTERVAL_S", 0.0)


def source(**kwargs):
    base = dict(tenant="ag", site="Airbus", dc="wd3", theme="prestige")
    base.update(kwargs)
    return WorkdaySource(**base)


def test_parses_listing_entries():
    assert len(source()._parse_list(LIST)) == 3


def test_maps_listing_fields():
    job = source()._parse_list(LIST)[0]

    assert job.source == "workday"
    assert job.title == "Summer Internship - Digital/AI Transformation"
    assert job.theme == "prestige"
    assert job.board == "ag"
    assert job.location == "Herndon Area, VA"


def test_url_points_at_the_public_posting_page():
    """The cxs endpoint would show raw JSON in Telegram and in cover letters."""
    job = source()._parse_list(LIST)[0]

    assert job.url.startswith("https://ag.wd3.myworkdayjobs.com/en-US/Airbus/job/")
    assert "/wday/cxs/" not in job.url


def test_description_is_empty_before_detail_fetch():
    assert source()._parse_list(LIST)[0].description == ""


def test_entries_without_a_path_are_dropped():
    """No externalPath means no reachable ad and no usable identity."""
    jobs = source()._parse_list({"jobPostings": [{"title": "Ghost"}]})

    assert jobs == []


def test_empty_payload_yields_no_jobs():
    assert source()._parse_list({}) == []


def test_the_data_centre_is_configurable():
    """Tenants are spread across wd1, wd3, wd5, wd12 — a default would 404."""
    job = source(dc="wd12", tenant="salesforce", site="External")._parse_list(LIST)[0]

    assert job.url.startswith("https://salesforce.wd12.myworkdayjobs.com/")


@pytest.mark.asyncio
async def test_detail_fills_description_and_date(monkeypatch):
    src = source()
    job = src._parse_list(LIST)[0]

    async def fake_get(url, timeout=30):
        return DETAIL

    monkeypatch.setattr(src, "_get_json", fake_get)
    await src._add_detail(job)

    assert len(job.description) > 1000
    assert "<" not in job.description
    assert job.posted_at is not None
    assert job.posted_at.tzinfo is not None


@pytest.mark.asyncio
async def test_detail_reads_the_country_object(monkeypatch):
    """Workday sends country as an object here and as a bare string elsewhere."""
    src = source()
    job = src._parse_list(LIST)[0]

    async def fake_get(url, timeout=30):
        return {"jobPostingInfo": {"country": {"descriptor": "France"},
                                   "jobDescription": "<p>Pipelines.</p>"}}

    monkeypatch.setattr(src, "_get_json", fake_get)
    await src._add_detail(job)

    assert job.country == "FR"
    assert job.description == "Pipelines."


@pytest.mark.asyncio
async def test_one_unreachable_ad_does_not_sink_the_tenant(monkeypatch):
    src = source()
    job = src._parse_list(LIST)[0]

    async def boom(url, timeout=30):
        raise RuntimeError("HTTP 500")

    monkeypatch.setattr(src, "_get_json", boom)
    await src._add_detail(job)

    assert job.description == ""


@pytest.mark.asyncio
async def test_one_dud_search_term_does_not_lose_the_others(monkeypatch):
    src = source(search_terms=["data engineer", "analytics engineer"])
    calls = []

    async def fake_post(url, payload, timeout=30):
        calls.append(payload["searchText"])
        if payload["searchText"] == "data engineer":
            raise RuntimeError("HTTP 500")
        return LIST

    async def no_detail(url, timeout=30):
        return {"jobPostingInfo": {}}

    monkeypatch.setattr(src, "_post_json", fake_post)
    monkeypatch.setattr(src, "_get_json", no_detail)
    monkeypatch.setattr(src, "_polite_pause", _noop)

    jobs = await src.fetch()

    assert calls == ["data engineer", "analytics engineer"]
    assert len(jobs) == 3


@pytest.mark.asyncio
async def test_a_tenant_failing_every_term_raises(monkeypatch):
    """A wrong tenant or site slug must be loud, not an empty board."""
    src = source(search_terms=["data engineer", "analytics engineer"])

    async def always_fails(url, payload, timeout=30):
        raise RuntimeError("HTTP 404")

    monkeypatch.setattr(src, "_post_json", always_fails)
    monkeypatch.setattr(src, "_polite_pause", _noop)

    with pytest.raises(RuntimeError, match="every search term failed"):
        await src.fetch()


@pytest.mark.asyncio
async def test_the_same_posting_found_by_two_terms_is_kept_once(monkeypatch):
    src = source(search_terms=["data engineer", "analytics engineer"])

    async def same_payload(url, payload, timeout=30):
        return LIST

    async def no_detail(url, timeout=30):
        return {"jobPostingInfo": {}}

    monkeypatch.setattr(src, "_post_json", same_payload)
    monkeypatch.setattr(src, "_get_json", no_detail)
    monkeypatch.setattr(src, "_polite_pause", _noop)

    assert len(await src.fetch()) == 3


@pytest.mark.asyncio
async def test_titles_in_scope_are_described_first(monkeypatch):
    """The detail budget is smaller than the tenant, so it must be spent well."""
    src = source(search_terms=["data"], title_filter=lambda t: "Spacecraft" in t)
    described = []

    async def fake_post(url, payload, timeout=30):
        return LIST

    async def fake_get(url, timeout=30):
        described.append(url)
        return {"jobPostingInfo": {}}

    monkeypatch.setattr(src, "_post_json", fake_post)
    monkeypatch.setattr(src, "_get_json", fake_get)
    monkeypatch.setattr(src, "_polite_pause", _noop)

    await src.fetch()

    assert "Spacecraft" in described[0]


async def _noop(*args, **kwargs):
    return None


@pytest.mark.asyncio
async def test_a_throttled_search_is_retried_once(monkeypatch):
    from src.sources import workday
    from src.sources.base import RateLimited
    src = source(search_terms=["data engineer"])
    calls = []

    async def post(url, payload, timeout=30):
        calls.append(url)
        if len(calls) == 1:
            raise RateLimited("HTTP 429", retry_after=0)
        return {"jobPostings": []}

    monkeypatch.setattr(src, "_post_json", post)
    monkeypatch.setattr(src, "_polite_pause", _noop)
    monkeypatch.setattr(workday.asyncio, "sleep", _noop)
    assert await src.fetch() == []
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_throttled_details_stop_the_tenant_and_skip_off_scope_titles(monkeypatch):
    from src.sources.base import RateLimited
    src = source(search_terms=["data"], title_filter=lambda t: "data" in t.lower())

    async def post(url, payload, timeout=30):
        return {"jobPostings": [
            {"title": "Data Engineer", "externalPath": "/job/A", "locationsText": "Paris"},
            {"title": "Data Analyst", "externalPath": "/job/B", "locationsText": "Paris"},
            {"title": "Sales Manager", "externalPath": "/job/C", "locationsText": "Paris"},
        ]}
    details = []

    async def get(url, timeout=30):
        details.append(url)
        raise RateLimited("HTTP 429")

    monkeypatch.setattr(src, "_post_json", post)
    monkeypatch.setattr(src, "_get_json", get)
    monkeypatch.setattr(src, "_polite_pause", _noop)
    jobs = await src.fetch()
    assert len(jobs) == 3
    assert len(details) == 1  # stopped at the first 429
    assert not any(u.endswith("/job/C") for u in details)


@pytest.mark.asyncio
async def test_calls_are_spaced_across_tenants(monkeypatch):
    from types import SimpleNamespace

    from src.sources import workday
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    now = [100.0]
    monkeypatch.setattr(workday.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(workday, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(workday, "_MIN_INTERVAL_S", 4.0)
    monkeypatch.setattr(workday, "_last_call", 0.0)
    await workday._pace()
    now[0] = 101.0
    await workday._pace()
    assert slept == [3.0]


# --- country facets (2026-11-30: Spanish hubs of global tenants) -------------

COUNTRY_FACETS = {"facets": [
    {"facetParameter": "Location_Country", "values": [
        {"descriptor": "Spain", "id": "es-id"},
        {"descriptor": "France", "id": "fr-id"}]},
    {"facetParameter": "locationMainGroup", "values": [
        {"facetParameter": "locations", "values": [
            {"descriptor": "Spain - Barcelona", "id": "bcn-site"}]}]},
]}
SITE_FACETS = {"facets": [
    {"facetParameter": "locationMainGroup", "values": [
        {"facetParameter": "locations", "values": [
            {"descriptor": "Spain - Barcelona", "id": "bcn-site"},
            {"descriptor": "Madrid", "id": "mad-site"},
            {"descriptor": "Basel", "id": "basel-site"}]}]},
]}


async def _search_with(monkeypatch, src, facets):
    bodies = []

    async def fake_post(url, payload, timeout=30):
        bodies.append(payload)
        return facets if payload["searchText"] == "" else LIST

    async def no_detail(url, timeout=30):
        return {"jobPostingInfo": {}}

    monkeypatch.setattr(src, "_post_json", fake_post)
    monkeypatch.setattr(src, "_get_json", no_detail)
    monkeypatch.setattr(src, "_polite_pause", _noop)
    await src.fetch()
    return [b for b in bodies if b["searchText"]]


@pytest.mark.asyncio
async def test_a_country_facet_restricts_every_search(monkeypatch):
    src = source(search_terms=["data analyst"], countries=["es"])
    searches = await _search_with(monkeypatch, src, COUNTRY_FACETS)
    # The country facet wins over the sites.
    assert searches[0]["appliedFacets"] == {"Location_Country": ["es-id"]}


@pytest.mark.asyncio
async def test_the_sites_in_the_country_stand_in_for_a_missing_country_facet(monkeypatch):
    """AstraZeneca, Roche, Nike only list their sites."""
    src = source(search_terms=["data analyst"], countries=["ES"])
    searches = await _search_with(monkeypatch, src, SITE_FACETS)
    assert searches[0]["appliedFacets"] == {"locations": ["bcn-site", "mad-site"]}


@pytest.mark.asyncio
async def test_no_facet_for_the_country_searches_the_world(monkeypatch):
    src = source(search_terms=["data analyst"], countries=["PT"])
    searches = await _search_with(monkeypatch, src, SITE_FACETS)
    assert "appliedFacets" not in searches[0]


@pytest.mark.asyncio
async def test_without_countries_no_facet_call_is_made(monkeypatch):
    src = source(search_terms=["data analyst"])
    bodies = []

    async def fake_post(url, payload, timeout=30):
        bodies.append(payload)
        return LIST

    async def no_detail(url, timeout=30):
        return {"jobPostingInfo": {}}

    monkeypatch.setattr(src, "_post_json", fake_post)
    monkeypatch.setattr(src, "_get_json", no_detail)
    monkeypatch.setattr(src, "_polite_pause", _noop)
    await src.fetch()
    assert [b["searchText"] for b in bodies] == ["data analyst"]
    assert "appliedFacets" not in bodies[0]
