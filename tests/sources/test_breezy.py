import json
from pathlib import Path

from src.sources.breezy import BreezySource

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "breezy.json").read_text(encoding="utf-8"))


def _jobs():
    return BreezySource("betclic-group", theme="sport")._parse(FIXTURE)


def test_parses_every_posting():
    assert len(_jobs()) == 2


def test_hybrid_role_is_not_remote():
    job = _jobs()[0]
    assert job.title == "AI-Augmented Data Engineer F/M"
    assert job.country == "FR"
    assert "Bordeaux" in job.location
    assert job.remote is False


def test_fully_remote_role_is_remote():
    assert _jobs()[1].remote is True


def test_maps_fields():
    job = _jobs()[0]
    assert job.source == "breezy"
    assert job.board == "betclic-group"
    assert job.url.startswith("https://betclic-group.breezy.hr/p/")
    assert "dbt" in job.description and "<b>" not in job.description
    assert job.posted_at is not None and job.posted_at.tzinfo is not None
