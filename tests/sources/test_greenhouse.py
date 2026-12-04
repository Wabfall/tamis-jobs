# tests/sources/test_greenhouse.py
import json
from pathlib import Path

import pytest

from src.sources.base import clean_html
from src.sources.greenhouse import GreenhouseSource

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "greenhouse.json").read_text(encoding="utf-8")
)


def test_clean_html_unescapes_twice_and_strips_tags():
    assert clean_html("&lt;p&gt;Hello &amp;amp; bye&lt;/p&gt;") == "Hello & bye"


def test_clean_html_handles_plain_text():
    assert clean_html("Just text") == "Just text"


def test_clean_html_handles_none():
    assert clean_html(None) == ""


def test_parses_all_jobs_from_payload():
    jobs = GreenhouseSource("algolia", theme="data")._parse(FIXTURE)
    assert len(jobs) == 2


def test_maps_fields_correctly():
    job = GreenhouseSource("algolia", theme="data")._parse(FIXTURE)[0]

    assert job.source == "greenhouse"
    assert job.title == "Senior Data Engineer"
    assert job.company == "Algolia"
    assert job.location == "Paris, France"
    assert job.country == "FR"
    assert job.url == "https://job-boards.greenhouse.io/algolia/jobs/6141481004"
    assert job.theme == "data"
    assert "dbt" in job.description
    assert "<p>" not in job.description
    assert job.posted_at.year == 2026


def test_detects_remote_postings():
    job = GreenhouseSource("algolia", theme="data")._parse(FIXTURE)[1]
    assert job.remote is True
    assert job.country is None


def test_missing_jobs_key_yields_empty_list():
    assert GreenhouseSource("algolia", theme="data")._parse({}) == []


def test_source_name_includes_board():
    assert GreenhouseSource("algolia", theme="data").name == "greenhouse:algolia"


async def test_fetch_raises_named_error_on_404(mocker):
    source = GreenhouseSource("doesnotexist", theme="data")
    mocker.patch.object(
        source, "_get_json", side_effect=RuntimeError("HTTP 404")
    )
    with pytest.raises(RuntimeError, match="doesnotexist"):
        await source.fetch()


def _entry(location, offices):
    return {"jobs": [{"absolute_url": "https://example.com/1", "title": "Data Analyst",
                      "location": {"name": location},
                      "offices": [{"name": name} for name in offices],
                      "content": "", "first_published": "2026-11-20T10:00:00Z"}]}


def test_a_work_mode_location_reads_the_country_from_the_offices():
    """Cloudflare writes "Hybrid" and puts the cities in `offices`."""
    job = GreenhouseSource("cloudflare", theme="data")._parse(
        _entry("Hybrid", ["Paris, France", "London, United Kingdom"]))[0]
    assert job.country == "FR"
    assert job.location == "Paris, France; London, United Kingdom"


def test_a_readable_location_ignores_the_offices():
    job = GreenhouseSource("x", theme="data")._parse(
        _entry("Lisbon, Portugal", ["Paris, France"]))[0]
    assert job.country == "PT"
    assert job.location == "Lisbon, Portugal"


def test_offices_without_a_known_country_keep_the_location():
    job = GreenhouseSource("x", theme="data")._parse(_entry("Hybrid", ["Remote"]))[0]
    assert job.country is None
    assert job.location == "Hybrid"
