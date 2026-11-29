import pytest

from src.calibration import MIN_SAMPLES, apply_bias, measure_bias


def test_no_bias_without_enough_evidence():
    """A factor drawn from three examples would be noise disguised as a
    measure."""
    assert measure_bias([(60000, 50000)] * (MIN_SAMPLES - 1)) is None


def test_measures_a_systematic_overestimate():
    # The model announces 60k where the real figure is 50k: +20 percent.
    assert measure_bias([(60000, 50000)] * MIN_SAMPLES) == pytest.approx(1.2, abs=0.01)


def test_measures_a_systematic_underestimate():
    assert measure_bias([(40000, 50000)] * MIN_SAMPLES) == pytest.approx(0.8, abs=0.01)


def test_uses_the_median_so_one_outlier_cannot_move_it():
    pairs = [(55000, 50000)] * MIN_SAMPLES + [(5_000_000, 50000)]
    assert measure_bias(pairs) == pytest.approx(1.1, abs=0.01)


def test_ignores_pairs_with_a_missing_or_zero_side():
    pairs = [(55000, 50000)] * MIN_SAMPLES + [(None, 50000), (55000, 0)]
    assert measure_bias(pairs) == pytest.approx(1.1, abs=0.01)


def test_an_absurd_factor_is_refused():
    """A factor of 5 signals a data problem, not a real bias."""
    assert measure_bias([(250000, 50000)] * MIN_SAMPLES) is None


def test_apply_bias_corrects_an_overestimate():
    assert apply_bias(60000, 1.2) == 50000


def test_apply_bias_is_a_no_op_without_a_factor():
    assert apply_bias(60000, None) == 60000


def test_apply_bias_handles_none_amount():
    assert apply_bias(None, 1.2) is None


class StubLLM:
    def __init__(self, estimate=(60000, 70000)):
        self.seen = []
        self._estimate = estimate

    async def score_job(self, job, liked, disliked):
        from src.llm import ScoreResult

        self.seen.append(job.id)
        return ScoreResult(
            growth=50, passion=50, stack=50, summary="", risks=[],
            language_required="en", seniority_fit="match",
            salary_min_eur=self._estimate[0], salary_max_eur=self._estimate[1],
            salary_confidence="medium",
        )


@pytest.fixture
def db(tmp_path):
    from src.database import Database

    return Database(str(tmp_path / "cal.db"))


async def test_calibration_pass_estimates_published_salaries(db):
    from src.calibration import run_calibration_pass
    from tests.conftest import make_job

    # Rejected by the country filter, hence never scored — but it publishes a
    # salary, which makes it a usable observation.
    job = make_job(url="https://us/1", country="US", salary_min=150000,
                   salary_max=150000, currency="USD")
    db.save(job, filter_reason="country:US")

    llm = StubLLM()
    n = await run_calibration_pass(db, llm, limit=10)

    assert n == 1
    assert llm.seen == [job.id]
    assert db.get_salary_observations()[0][0] == 65000


async def test_calibration_pass_skips_already_measured_postings(db):
    from src.calibration import run_calibration_pass
    from tests.conftest import make_job

    job = make_job(url="https://us/1", salary_min=150000, currency="USD")
    job.salary_estimate_min, job.salary_estimate_max = 60000, 70000
    db.save(job, filter_reason="country:US")

    assert await run_calibration_pass(db, StubLLM(), limit=10) == 0


async def test_calibration_pass_ignores_postings_without_a_published_salary(db):
    from src.calibration import run_calibration_pass
    from tests.conftest import make_job

    db.save(make_job(salary_min=None), filter_reason="country:US")
    assert await run_calibration_pass(db, StubLLM(), limit=10) == 0


async def test_calibration_pass_respects_its_budget(db):
    from src.calibration import run_calibration_pass
    from tests.conftest import make_job

    for i in range(10):
        db.save(make_job(url=f"https://us/{i}", salary_min=150000, currency="USD"),
                filter_reason="country:US")

    assert await run_calibration_pass(db, StubLLM(), limit=3) == 3


def test_bias_is_measured_per_market():
    from src.calibration import measure_bias_by_market

    obs = ([(75000, 100000, "USD")] * MIN_SAMPLES
           + [(55000, 50000, "EUR")] * MIN_SAMPLES)

    factors = measure_bias_by_market(obs)

    assert factors["USD"] == pytest.approx(0.75, abs=0.01)
    assert factors["EUR"] == pytest.approx(1.10, abs=0.01)


def test_a_market_without_enough_evidence_gets_no_factor():
    from src.calibration import measure_bias_by_market

    obs = [(75000, 100000, "USD")] * MIN_SAMPLES + [(55000, 50000, "EUR")] * 3

    factors = measure_bias_by_market(obs)

    assert "USD" in factors
    assert "EUR" not in factors, "3 points ne font pas une mesure"


def test_expected_currency_maps_countries_to_their_market():
    from src.calibration import expected_currency

    assert expected_currency("ES") == "EUR"
    assert expected_currency("FR") == "EUR"
    assert expected_currency("GB") == "GBP"
    assert expected_currency("US") == "USD"
    assert expected_currency("SE") == "SEK"
    assert expected_currency(None) == "EUR"


def test_bias_for_a_european_job_ignores_american_evidence():
    """The heart of the problem: American salaries are structurally higher.
    Correcting a European estimate with a factor measured in the United States
    would degrade it."""
    from src.calibration import bias_for

    factors = {"USD": 0.75}

    assert bias_for("ES", factors) is None
    assert bias_for("US", factors) == 0.75
