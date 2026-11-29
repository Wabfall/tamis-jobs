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
