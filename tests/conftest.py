from datetime import datetime, timedelta, timezone

from src.models import Job

# The core's tests read the example configuration: this instance's own
# config.yml is checked by perso/perso_tests.
EXAMPLE_CONFIG = "config.example.yml"


def make_job(**kwargs) -> Job:
    defaults = dict(
        source="greenhouse",
        url="https://boards.greenhouse.io/algolia/jobs/1",
        title="Data Engineer",
        company="Algolia",
        location="Paris, France",
        country="FR",
        description="Python, dbt, BigQuery. English speaking team.",
        # Relative, never a fixed date: `max_age_days` rejects a job that is
        # too old, and a frozen date made 49 tests fail once 45 days had
        # passed.
        posted_at=datetime.now(timezone.utc) - timedelta(days=2),
        theme="data",
    )
    defaults.update(kwargs)
    return Job(**defaults)


def make_query(source="wttj", term="data engineer", country="FR", *,
               place=None, radius_km=0, depts=(),
               contracts=("permanent", "contractor"), users=(1,)):
    """A search plan query; `place` is a reference-data id (`fr:city:paris`) or
    None for the whole country."""
    from src import places
    from src.search_plan import Query
    return Query(source=source, term=term, country=country,
                 place=places.PLACES[place] if place else None,
                 radius_km=radius_km, depts=tuple(depts),
                 contracts=frozenset(contracts), users=frozenset(users))


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_extensions():
    """Every test runs on a known registry: the core, plus this instance's
    private package when it is there. An extension installed on the machine or
    a JOB_HUNTER_EXTENSIONS left in the shell must not change what a test
    sees."""
    from src import extensions

    from tests import instance

    extensions.reset(instance.registry())
    yield
    extensions.reset()
