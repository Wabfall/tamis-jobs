import json
from pathlib import Path

from src.sources.lever import LeverSource

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "lever.json").read_text(encoding="utf-8")
)


def test_parses_root_level_list():
    assert len(LeverSource("example", theme="data")._parse(FIXTURE)) == 1


def test_maps_fields_correctly():
    job = LeverSource("example", theme="data")._parse(FIXTURE)[0]

    assert job.source == "lever"
    assert job.title == "Data Engineer"
    assert job.location == "London, United Kingdom"
    assert job.country == "GB"
    assert job.url == "https://jobs.lever.co/example/ac978161"
    assert "Spark" in job.description


def test_converts_millisecond_epoch_to_datetime():
    job = LeverSource("example", theme="data")._parse(FIXTURE)[0]
    assert job.posted_at is not None
    assert job.posted_at.year == 2025


def test_empty_list_is_not_an_error():
    assert LeverSource("example", theme="data")._parse([]) == []


def test_eu_instance_host():
    from src.sources.lever import LeverSource
    assert LeverSource("kaiko", theme="data", host="api.eu.lever.co").host == "api.eu.lever.co"
    assert LeverSource("spotify", theme="music").host == "api.lever.co"
