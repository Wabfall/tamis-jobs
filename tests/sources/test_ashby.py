import json
from pathlib import Path

from src.sources.ashby import AshbySource, parse_compensation

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "ashby.json").read_text(encoding="utf-8")
)


def test_parses_all_jobs():
    assert len(AshbySource("qonto", theme="data")._parse(FIXTURE)) == 2


def test_maps_fields_correctly():
    job = AshbySource("qonto", theme="data")._parse(FIXTURE)[0]

    assert job.source == "ashby"
    assert job.title == "Data Engineer"
    assert job.company == "Qonto"
    assert job.location == "Barcelona"
    assert job.country == "ES"
    assert job.url == "https://jobs.ashbyhq.com/qonto/b8f83116"
    assert job.description == "Build data pipelines with dbt and BigQuery."
    assert job.remote is False


def test_prefers_explicit_country_code_over_inference():
    job = AshbySource("qonto", theme="data")._parse(FIXTURE)[0]
    assert job.country == "ES"


def test_handles_missing_address():
    job = AshbySource("qonto", theme="data")._parse(FIXTURE)[1]
    assert job.remote is True
    assert job.salary_min is None


def test_parses_compensation_range():
    assert parse_compensation("€55,000 - €70,000") == (55000, 70000, "EUR")


def test_parses_compensation_in_k_notation():
    assert parse_compensation("€55k - €70k") == (55000, 70000, "EUR")


def test_parses_compensation_in_pounds():
    assert parse_compensation("£60,000 - £80,000") == (60000, 80000, "GBP")


def test_compensation_returns_none_when_absent():
    assert parse_compensation(None) == (None, None, None)


def test_compensation_ignores_unparsable_text():
    assert parse_compensation("Competitive salary") == (None, None, None)


def test_salary_is_attached_to_job():
    job = AshbySource("qonto", theme="data")._parse(FIXTURE)[0]
    assert job.salary_min == 55000
    assert job.salary_max == 70000
    assert job.currency == "EUR"


def test_decimal_k_notation_is_not_multiplied_twice():
    """'£84.5K' means 84500, not 845000: stripping the decimal point before
    applying the K multiplier inflates the figure tenfold."""
    assert parse_compensation("£84.5K – £99.3K • Offers Equity") == (84500, 99300, "GBP")


def test_european_thousands_separator_still_works():
    assert parse_compensation("€55.000 - €70.000") == (55000, 70000, "EUR")


def test_plain_k_notation_without_decimals():
    assert parse_compensation("$150K - $350K") == (150000, 350000, "USD")


def test_daily_rates_are_not_read_as_annual_salaries():
    """A day rate must not enter the model as a yearly figure."""
    assert parse_compensation("£845 - £993 per day") == (None, None, None)


def test_hourly_rates_are_rejected_too():
    assert parse_compensation("$60 - $80 / hour") == (None, None, None)


def test_implausible_annual_figures_are_rejected():
    assert parse_compensation("€500 - €900") == (None, None, None)
