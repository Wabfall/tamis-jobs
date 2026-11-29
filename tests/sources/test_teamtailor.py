from pathlib import Path

import pytest

from src.sources.teamtailor import TeamtailorSource

FIXTURE = (Path(__file__).parent / "fixtures" / "teamtailor.rss").read_text(encoding="utf-8")


def _jobs():
    return TeamtailorSource("deezer", theme="music")._parse(FIXTURE)


def test_parses_every_item():
    assert len(_jobs()) == 2


def test_reads_place_from_the_teamtailor_extension():
    job = _jobs()[0]
    assert job.location == "Paris, France"
    assert job.country == "FR"


def test_maps_fields():
    job = _jobs()[0]
    assert job.source == "teamtailor"
    assert job.company == "Deezer"
    assert job.board == "deezer"
    assert job.title.startswith("Senior Data Platform Engineer")
    assert job.url.startswith("https://deezer.teamtailor.com/jobs/")
    assert "Airflow" in job.description and "<b>" not in job.description
    assert job.posted_at is not None and job.posted_at.tzinfo is not None
    assert job.remote is False


def test_broken_feed_raises_a_named_error():
    with pytest.raises(RuntimeError, match="teamtailor board 'deezer'"):
        TeamtailorSource("deezer", theme="music")._parse("<rss><channel>")


def test_custom_domain_host_is_used():
    assert TeamtailorSource("spendesk", theme="data", host="career.spendesk.com").host == "career.spendesk.com"
    assert TeamtailorSource("deezer", theme="music").host == "deezer.teamtailor.com"
