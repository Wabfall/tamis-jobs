from pathlib import Path

from src.sources.talentsoft import TalentsoftSource

FEED = (Path(__file__).parent / "fixtures" / "talentsoft.rss").read_text(encoding="utf-8")


def _jobs():
    return TalentsoftSource(host="recrutement.matmut.fr", board="matmut", theme="prestige")._parse(FEED)


def test_parses_items_and_strips_reference_prefix():
    jobs = _jobs()
    assert len(jobs) == 2
    assert jobs[0].title == "CHARGE AFFAIRES ENTREPRISES MONTAUBAN F/H"


def test_reads_address_and_contract_from_categories():
    job = _jobs()[0]
    assert job.location == "montauban"
    assert job.country == "FR"
    assert job.description.startswith("Contrat : DUREE INDETERMINEE.")
    assert "pipelines data" in job.description


def test_link_is_unescaped():
    assert "&amp;" not in _jobs()[0].url
    assert _jobs()[0].source == "talentsoft" and _jobs()[0].board == "matmut"
