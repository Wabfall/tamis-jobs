import json
from pathlib import Path

import pytest

from src.sources.amazon import AmazonSource

HERE = Path(__file__).parent / "fixtures"
SEARCH = json.loads((HERE / "amazon_search.json").read_text(encoding="utf-8"))


def test_parses_jobs():
    assert len(AmazonSource()._parse(SEARCH)) == 3


def test_maps_fields():
    job = AmazonSource()._parse(SEARCH)[0]

    assert job.source == "amazon"
    assert job.company == "Amazon"
    assert job.title
    assert job.url.startswith("https://www.amazon.jobs/")


def test_alpha3_country_codes_are_converted():
    """Amazon speaks ISO alpha-3; the database and the filters speak alpha-2."""
    job = AmazonSource()._parse({"jobs": [dict(
        SEARCH["jobs"][0], country_code="FRA")]})[0]

    assert job.country == "FR"


def test_an_unknown_country_code_is_none_not_a_guess():
    job = AmazonSource()._parse({"jobs": [dict(
        SEARCH["jobs"][0], country_code="ZZZ")]})[0]

    assert job.country is None


def test_qualifications_reach_the_description():
    """They carry the years of experience and the stack.

    Without them the model judges seniority on a marketing paragraph.
    """
    job = AmazonSource()._parse({"jobs": [dict(
        SEARCH["jobs"][0],
        description="<p>Team blurb.</p>",
        basic_qualifications="- 3+ years of data engineering<br/>",
        preferred_qualifications="- Spark, dbt<br/>",
    )]})[0]

    assert "Team blurb." in job.description
    assert "3+ years of data engineering" in job.description
    assert "Spark, dbt" in job.description
    assert "<br/>" not in job.description


def test_the_human_date_is_parsed():
    job = AmazonSource()._parse({"jobs": [dict(
        SEARCH["jobs"][0], posted_date="May 21, 2026")]})[0]

    assert job.posted_at is not None
    assert (job.posted_at.year, job.posted_at.month, job.posted_at.day) == (2026, 5, 21)


def test_an_unparsable_date_is_none():
    job = AmazonSource()._parse({"jobs": [dict(
        SEARCH["jobs"][0], posted_date="hier")]})[0]

    assert job.posted_at is None


def test_jobs_without_a_path_are_dropped():
    assert AmazonSource()._parse({"jobs": [{"title": "Ghost"}]}) == []


@pytest.mark.asyncio
async def test_the_country_filter_is_sent_not_loc_query(monkeypatch):
    """`loc_query=France` is silently ignored and returns the world.

    It answers 714 openings whose first hits sit in Bengaluru; `country=FRA`
    returns six. Sending the wrong one overstates Amazon France a hundredfold.
    """
    src = AmazonSource(search_terms=["data engineer"], countries=["FRA"])
    seen = []

    async def capture(url, timeout=30):
        seen.append(url)
        return SEARCH

    monkeypatch.setattr(src, "_get_json", capture)
    monkeypatch.setattr(src, "_polite_pause", _noop)
    await src.fetch()

    assert "country=FRA" in seen[0]
    assert "loc_query" not in seen[0]


@pytest.mark.asyncio
async def test_every_term_failing_raises(monkeypatch):
    src = AmazonSource(search_terms=["data engineer"])

    async def boom(url, timeout=30):
        raise RuntimeError("HTTP 503")

    monkeypatch.setattr(src, "_get_json", boom)
    monkeypatch.setattr(src, "_polite_pause", _noop)

    with pytest.raises(RuntimeError, match="every search term failed"):
        await src.fetch()


async def _noop(*args, **kwargs):
    return None
