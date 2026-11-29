"""Recruitee and Manfred adapters (Barcelona sources, 2026-11-29)."""

from src.sources.recruitee import RecruiteeSource


def test_a_recruitee_offer_becomes_a_job():
    payload = {"offers": [{
        "title": "RevOps Specialist", "status": "published",
        "careers_url": "https://jobs.holded.com/o/revops-specialist",
        "city": "Barcelona", "country": "Spain", "country_code": "ES",
        "company_name": "Holded", "remote": False,
        "description": "<p>Automate the <b>CRM</b>.</p>",
        "requirements": "<ul><li>HubSpot</li></ul>",
        "published_at": "2026-11-10 14:21:41 UTC",
    }, {"title": "Draft", "status": "draft"}]}

    jobs = RecruiteeSource("holded", theme="data")._parse(payload)

    assert len(jobs) == 1
    job = jobs[0]
    assert job.title == "RevOps Specialist"
    assert job.company == "Holded"
    assert job.country == "ES"
    assert job.location == "Barcelona, Spain"
    assert "CRM" in job.description and "HubSpot" in job.description
    assert job.posted_at.year == 2026 and job.posted_at.tzinfo is not None
