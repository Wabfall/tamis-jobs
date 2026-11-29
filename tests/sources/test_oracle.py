import asyncio
import json
from pathlib import Path

from src.sources.oracle import OracleRecruitingSource

LIST = json.loads((Path(__file__).parent / "fixtures" / "oracle_list.json").read_text(encoding="utf-8"))
HOST = "fa-eoic-saasfaprod1.fa.ocs.oraclecloud.com"


def _source(**kw):
    return OracleRecruitingSource(host=HOST, site="CX", board="hermes", theme="prestige", **kw)


def test_parses_requisitions():
    jobs = [job for _, job in _source()._parse_list(LIST)]
    assert len(jobs) == 2
    french = jobs[1]
    assert french.title == "CDI - Data Manager (H/F)"
    assert french.country == "FR"
    assert "PANTIN" in french.location
    assert french.url == f"https://{HOST}/hcmUI/CandidateExperience/fr/sites/CX/job/23445"
    assert french.source == "oracle" and french.board == "hermes"


def test_detail_fills_description_and_remote():
    source = _source()
    job_id, job = source._parse_list(LIST)[1]

    async def fake_get_json(url, timeout=30):
        assert "recruitingCEJobRequisitionDetails" in url and job_id in url
        return {"items": [{"ExternalDescriptionStr": "<p>Pilot the <b>data</b> platform.</p>",
                           "WorkplaceTypeCode": "ORA_REMOTE"}]}

    source._get_json = fake_get_json
    asyncio.run(source._add_detail(job_id, job))
    assert job.description == "Pilot the data platform."
    assert job.remote is True


def test_every_term_failing_raises():
    source = _source(search_terms=["data"])

    async def failing(url, timeout=30):
        raise RuntimeError("HTTP 500")

    source._get_json = failing
    source._polite_pause = lambda *a, **k: asyncio.sleep(0)
    try:
        asyncio.run(source.fetch())
    except RuntimeError as e:
        assert "every search term failed" in str(e)
    else:
        raise AssertionError("expected RuntimeError")
