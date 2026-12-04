import pytest

from src.sources.infojobs import InfoJobsSource
from tests.conftest import make_query

# Response shape reconstructed from the public documentation
# (developer.infojobs.net, offer list v9). IT HAS NOT BEEN CHECKED AGAINST A
# REAL RESPONSE: no application was registered on 2026-11-30. These tests
# guarantee the adapter's behaviour, not the schema's accuracy.
ITEM = {
    "id": "a1b2c3",
    "title": "Business Automation Specialist (RPA / n8n)",
    "province": {"id": 9, "value": "Barcelona"},
    "city": "Barcelona",
    "link": "https://www.infojobs.net/barcelona/business-automation/of-ia1b2c3",
    "contractType": {"id": 1, "value": "Indefinido"},
    "salaryMin": {"id": 7, "value": "36.000 €"},
    "salaryMax": {"id": 9, "value": "45.000 €"},
    "salaryPeriod": {"id": 3, "value": "Bruto/año"},
    "teleworking": {"id": 2, "value": "Híbrido"},
    "published": "2026-11-28T09:15:00.000Z",
    "author": {"id": "x", "name": "ACME Barcelona SL"},
    "requirementMin": "2 años con UiPath, Make o n8n; HubSpot.",
}


def source():
    return InfoJobsSource(client_id="id", client_secret="secret-key")


def test_is_not_configured_without_its_two_secrets(monkeypatch):
    monkeypatch.delenv("INFOJOBS_CLIENT_ID", raising=False)
    monkeypatch.delenv("INFOJOBS_CLIENT_SECRET", raising=False)
    assert InfoJobsSource().configured is False
    monkeypatch.setenv("INFOJOBS_CLIENT_ID", "id")
    monkeypatch.setenv("INFOJOBS_CLIENT_SECRET", "secret")
    assert InfoJobsSource().configured is True


def test_an_item_is_a_partial_spanish_job():
    job, = source()._parse([ITEM])

    assert job.title == "Business Automation Specialist (RPA / n8n)"
    assert job.company == "ACME Barcelona SL"
    assert job.location == "Barcelona"
    assert job.country == "ES"
    assert (job.salary_min, job.salary_max, job.currency) == (36000, 45000, "EUR")
    assert job.description_partial is True
    assert job.contract == "permanent"
    assert job.remote is False


def test_a_self_employed_contract_is_a_mission_and_a_monthly_pay_is_dropped():
    job, = source()._parse([dict(ITEM, contractType={"value": "Autónomo"},
                                 salaryPeriod={"value": "Bruto/mes"},
                                 teleworking={"value": "Solo teletrabajo"})])

    assert job.contract == "contractor"
    assert job.salary_min is None and job.currency is None
    assert job.remote is True


def test_the_url_searches_the_term_newest_first_over_a_week():
    url = source()._url(make_query("infojobs", term="rpa developer", country="ES"), 2)

    assert url.startswith("https://api.infojobs.net/api/9/offer?")
    assert "q=rpa+developer" in url and "page=2" in url
    assert "order=updated-desc" in url and "sinceDate=_7_DAYS" in url
    assert "secret-key" not in url


@pytest.mark.asyncio
async def test_a_failure_never_logs_the_secret(monkeypatch, caplog):
    async def refused(self, url):
        raise RuntimeError("HTTP 401")

    monkeypatch.setattr(InfoJobsSource, "_get", refused)
    src = source()
    src.use_queries([make_query("infojobs", country="ES")])

    with pytest.raises(RuntimeError, match="every query failed"):
        await src.fetch()
    assert "secret-key" not in caplog.text


@pytest.mark.asyncio
async def test_only_spain_is_queried_and_pages_stop_at_the_last(monkeypatch):
    called = []

    async def fake_get(self, url):
        called.append(url)
        return {"items": [ITEM], "totalPages": 1}

    monkeypatch.setattr(InfoJobsSource, "_get", fake_get)
    src = source()
    src.use_queries([make_query("infojobs", country="FR"),
                     make_query("infojobs", country="ES")])

    jobs = await src.fetch()

    assert len(called) == 1
    assert [q.country for q in src.ran] == ["ES"]
    assert jobs[0].query == src.ran[0].key
