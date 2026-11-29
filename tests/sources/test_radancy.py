import json
from pathlib import Path

from src.sources.radancy import RadancySource

PAYLOAD = json.loads((Path(__file__).parent / "fixtures" / "radancy.json").read_text(encoding="utf-8"))


def _jobs():
    return RadancySource(host="careers.loreal.com", board="loreal", theme="prestige")._parse(PAYLOAD["results"])


def test_parses_result_links():
    jobs = _jobs()
    assert len(jobs) == 2
    assert all(j.url.startswith("https://careers.loreal.com/en/job/") for j in jobs)


def test_unescapes_title_and_reads_place():
    job = _jobs()[1]
    assert job.title == "Cloud Security Engineer, Data & Agentic Platform"
    assert job.location.startswith("Saint-Ouen")
    assert job.country == "FR"
    assert job.description_partial is True


def test_search_url_carries_keywords_and_location():
    url = RadancySource(host="careers.loreal.com", board="loreal", theme="prestige")._url("data engineer")
    assert url.startswith("https://careers.loreal.com/en/search-jobs/results?")
    assert "Keywords=data+engineer" in url and "Location=France" in url
