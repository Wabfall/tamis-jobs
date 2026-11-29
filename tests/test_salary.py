"""What an amount is worth per year, and whether it is believable.

These rules lived in three copies — Ashby parser, calibration queries — and
nowhere in the scorer, which is nevertheless the only place where a wrong
amount really moves a score.
"""

import pytest

from src.salary import MAX_ANNUAL, MIN_ANNUAL, annualise, daily_rate_to_annual, plausible_annual


class TestPlausibleAnnual:
    def test_an_ordinary_salary_passes(self):
        assert plausible_annual(55000) == 55000

    @pytest.mark.parametrize("amount", [25, 3800, 12000, 1_200_000])
    def test_an_implausible_amount_becomes_unknown(self, amount):
        """An unknown beats a false value.

        Out of bounds, the money axis is removed and its weight goes back to
        the others. Keeping the value buried the job under an absurd disposable
        income whose cause nobody saw.
        """
        assert plausible_annual(amount) is None

    def test_the_bounds_themselves_are_accepted(self):
        assert plausible_annual(MIN_ANNUAL) == MIN_ANNUAL
        assert plausible_annual(MAX_ANNUAL) == MAX_ANNUAL

    def test_none_and_garbage_stay_none(self):
        assert plausible_annual(None) is None
        assert plausible_annual("beaucoup") is None


class TestAnnualise:
    def test_a_monthly_figure_is_multiplied_by_twelve(self):
        """"3,800 EUR per month" is not an annual salary of 3,800 EUR.

        Indeed publishes monthly and hourly figures in France. Read as annual,
        disposable income collapses and a decent job is buried by a unit error.
        """
        assert annualise(3800, "monthly") == 45600

    def test_an_hourly_figure_uses_the_legal_year(self):
        assert annualise(25, "hourly") == 25 * 1607

    def test_a_yearly_figure_is_left_alone(self):
        assert annualise(55000, "yearly") == 55000

    @pytest.mark.parametrize("period", [None, "", "per fortnight", "unknown"])
    def test_an_unusable_period_refuses_rather_than_assumes(self, period):
        """Assuming annual is precisely the error being repaired here."""
        assert annualise(50000, period) is None


class TestDailyRate:
    def test_a_day_rate_becomes_a_yearly_revenue(self):
        assert daily_rate_to_annual(500, 200) == 100_000

    def test_no_rate_stays_unknown(self):
        assert daily_rate_to_annual(None, 200) is None
        assert daily_rate_to_annual(0, 200) is None
