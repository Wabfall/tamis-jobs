import json
from pathlib import Path

from src.sources.workable import WorkableSource

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "workable.json").read_text(encoding="utf-8"))


def _jobs():
    return WorkableSource("huggingface", theme="prestige")._parse(FIXTURE)


def test_parses_every_job():
    assert len(_jobs()) == 2


def test_emea_remote_job_is_french_and_remote():
    job = _jobs()[0]
    assert "EMEA" in job.title
    assert job.country == "FR"
    assert job.remote is True


def test_us_job_keeps_its_country():
    assert _jobs()[1].country == "US"


def test_maps_fields():
    job = _jobs()[0]
    assert job.source == "workable"
    assert job.board == "huggingface"
    assert job.url.startswith("https://apply.workable.com/j/")
    assert "Python" in job.description and "<b>" not in job.description
    assert job.posted_at is not None


def test_a_throttled_board_is_retried_once(monkeypatch):
    import asyncio

    from src.sources import workable
    from src.sources.base import RateLimited
    src = WorkableSource("huggingface", theme="prestige")
    calls = []

    async def get(url, timeout=30):
        calls.append(url)
        if len(calls) == 1:
            raise RateLimited("HTTP 429", retry_after=0)
        return FIXTURE

    async def no_sleep(*a, **k):
        return None

    monkeypatch.setattr(src, "_get_json", get)
    monkeypatch.setattr(workable.asyncio, "sleep", no_sleep)
    jobs = asyncio.run(src.fetch())
    assert len(calls) == 2 and len(jobs) == 2
