import json
from pathlib import Path

from src.sources.smartrecruiters import SmartRecruitersSource

HERE = Path(__file__).parent / "fixtures"
LIST = json.loads((HERE / "smartrecruiters_list.json").read_text(encoding="utf-8"))
DETAIL = json.loads((HERE / "smartrecruiters_detail.json").read_text(encoding="utf-8"))


def test_parses_listing_entries():
    jobs = SmartRecruitersSource("Believe", theme="music")._parse_list(LIST)
    assert len(jobs) == 2


def test_maps_listing_fields():
    job = SmartRecruitersSource("Believe", theme="music")._parse_list(LIST)[0]

    assert job.source == "smartrecruiters"
    assert job.title == "Data Engineer"
    assert job.company == "Believe"
    assert job.location == "Paris"
    assert job.country == "FR"
    assert job.theme == "music"
    assert job.url.endswith("744000144755819")


def test_uppercases_the_lowercase_country_code():
    job = SmartRecruitersSource("Believe", theme="music")._parse_list(LIST)[1]
    assert job.country == "DE"
    assert job.remote is True


def test_description_is_empty_before_detail_fetch():
    job = SmartRecruitersSource("Believe", theme="music")._parse_list(LIST)[0]
    assert job.description == ""


def test_detail_sections_are_concatenated_and_stripped():
    text = SmartRecruitersSource("Believe", theme="music")._parse_detail(DETAIL)
    assert "We are Believe." in text
    assert "Build pipelines in Python and dbt." in text
    assert "3 years of experience." in text
    assert "<p>" not in text


def test_detail_handles_missing_sections():
    assert SmartRecruitersSource("Believe", theme="music")._parse_detail({}) == ""


def test_url_points_at_the_public_posting_page():
    """The API endpoint would show raw JSON in Telegram and in cover letters."""
    job = SmartRecruitersSource("Believe", theme="music")._parse_list(LIST)[0]

    assert job.url == "https://jobs.smartrecruiters.com/Believe/744000144755819"
    assert "api.smartrecruiters.com" not in job.url


def test_detail_order_puts_matching_titles_first():
    """The detail query budget is smaller than the board. Spent in publication
    order, it went on ads the filter then rejects, and relevant jobs reached
    scoring with an empty description."""
    source = SmartRecruitersSource(
        "Believe", theme="music",
        title_filter=lambda title: "analytics" in title.lower(),
    )
    jobs = source._parse_list(LIST)

    ordered = source._detail_order(jobs)
    assert ordered[0].title == "Analytics Engineer"
    assert {j.title for j in ordered} == {j.title for j in jobs}


def test_detail_order_is_a_no_op_without_a_filter():
    source = SmartRecruitersSource("Believe", theme="music")
    jobs = source._parse_list(LIST)
    assert [j.title for j in source._detail_order(jobs)] == [j.title for j in jobs]


def test_the_board_slug_is_recorded_on_every_posting():
    jobs = SmartRecruitersSource("Believe", theme="music")._parse_list(LIST)
    assert {j.board for j in jobs} == {"Believe"}
