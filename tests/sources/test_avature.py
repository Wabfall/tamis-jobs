from pathlib import Path

from src.sources.avature import AvatureSource

PAGE = (Path(__file__).parent / "fixtures" / "avature.html").read_text(encoding="utf-8")


def _jobs():
    return AvatureSource(host="jobs.totalenergies.com", path="fr_FR/careers",
                         board="totalenergies", theme="prestige")._parse(PAGE)


def test_parses_each_result_block():
    assert len(_jobs()) == 2


def test_reads_country_contract_and_date():
    lead = [j for j in _jobs() if j.title == "LEAD DATA ENGINEER SENIOR"][0]
    assert lead.url.endswith("/JobDetail/LEAD-DATA-ENGINEER-SENIOR/86041")
    assert lead.country == "FR"
    assert "CDI" in lead.description
    assert lead.posted_at is not None and lead.posted_at.day == 9
    assert lead.description_partial is True
    assert lead.source == "avature" and lead.board == "totalenergies"
