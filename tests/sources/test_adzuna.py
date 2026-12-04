import pytest

from src.sources.adzuna import AdzunaSource
from tests.conftest import make_query

# Response shape reconstructed from the public documentation
# (developer.adzuna.com). IT HAS NOT BEEN CHECKED AGAINST A REAL RESPONSE: no
# key existed on 2026-11-08. These tests guarantee the adapter's behaviour,
# not the schema's accuracy.
RESULT = {
    "id": "4523160012",
    "title": "<strong>Data</strong> Engineer",
    "description": "We are looking for a data engineer to build pipelines…",
    "created": "2026-11-05T10:12:00Z",
    "redirect_url": "https://www.adzuna.co.uk/jobs/land/ad/4523160012",
    "company": {"display_name": "ACME Ltd"},
    "location": {"display_name": "Soho, Central London",
                 "area": ["UK", "London", "Central London", "Soho"]},
    "salary_min": 60000, "salary_max": 75000, "salary_is_predicted": "0",
    "contract_type": "permanent",
}


def source():
    return AdzunaSource(app_id="id", app_key="secret-key")


def test_is_not_configured_without_its_two_keys(monkeypatch):
    monkeypatch.delenv("ADZUNA_APP_ID", raising=False)
    monkeypatch.delenv("ADZUNA_APP_KEY", raising=False)
    assert AdzunaSource().configured is False
    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    assert AdzunaSource().configured is False
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    assert AdzunaSource().configured is True


def test_a_result_is_a_partial_job_with_its_city_first():
    job, = source()._parse([RESULT], "GB")

    assert job.title == "Data Engineer"
    assert job.company == "ACME Ltd"
    # The city first, where `city_key` and `finance.cities` look.
    assert job.location == "Central London, London"
    assert job.country == "GB"
    assert (job.salary_min, job.salary_max, job.currency) == (60000, 75000, "GBP")
    assert job.description_partial is True
    assert job.contract == "permanent"


def test_a_predicted_salary_is_dropped_and_a_contract_is_a_mission():
    job, = source()._parse([dict(RESULT, salary_is_predicted="1",
                                 contract_type="contract")], "DE")

    assert job.salary_min is None and job.salary_max is None and job.currency is None
    assert job.contract == "contractor"


def test_the_url_names_the_country_term_and_key():
    url = source()._url(make_query("adzuna", country="NL"), 2)

    assert url.startswith("https://api.adzuna.com/v1/api/jobs/nl/search/2?")
    assert "what=data+engineer" in url and "app_key=secret-key" in url
    assert "sort_by=date" in url


@pytest.mark.asyncio
async def test_a_failure_never_logs_the_key(monkeypatch, caplog):
    async def refused(self, url):
        raise RuntimeError("HTTP 401")

    monkeypatch.setattr(AdzunaSource, "_get", refused)
    src = source()
    src.use_queries([make_query("adzuna", country="GB")])

    with pytest.raises(RuntimeError, match="every query failed"):
        await src.fetch()
    assert "secret-key" not in caplog.text


@pytest.mark.asyncio
async def test_a_country_adzuna_does_not_serve_is_not_queried(monkeypatch):
    called = []

    async def fake_get(self, url):
        called.append(url)
        return {"results": [RESULT]}

    monkeypatch.setattr(AdzunaSource, "_get", fake_get)
    src = source()
    src.use_queries([make_query("adzuna", country="PT"),
                     make_query("adzuna", country="GB")])

    jobs = await src.fetch()

    assert len(called) == 1 and "/gb/" in called[0]
    assert [q.country for q in src.ran] == ["GB"]
    assert jobs[0].query == src.ran[0].key
