# tests/test_dedup.py
from src.dedup import _role_key, content_fingerprint, deduplicate
from tests.conftest import make_job


def test_same_job_from_two_sources_shares_a_fingerprint():
    a = make_job(source="greenhouse", url="https://gh/1",
                 title="Senior Data Engineer", company="Algolia", location="Paris, France")
    b = make_job(source="jobspy", url="https://linkedin/1",
                 title="Senior Data Engineer (F/H)", company="Algolia SAS", location="Paris")
    assert content_fingerprint(a) == content_fingerprint(b)


def test_different_titles_have_different_fingerprints():
    a = make_job(title="Data Engineer", company="Algolia")
    b = make_job(title="Machine Learning Engineer", company="Algolia")
    assert content_fingerprint(a) != content_fingerprint(b)


def test_same_title_at_different_companies_differs():
    a = make_job(title="Data Engineer", company="Algolia")
    b = make_job(title="Data Engineer", company="Qonto")
    assert content_fingerprint(a) != content_fingerprint(b)


def test_deduplicate_keeps_one_per_fingerprint():
    a = make_job(source="greenhouse", url="https://gh/1")
    b = make_job(source="jobspy", url="https://linkedin/1")
    assert len(deduplicate([a, b])) == 1


def test_deduplicate_prefers_the_ats_source_over_the_aggregator():
    aggregated = make_job(source="jobspy", url="https://linkedin/1")
    ats = make_job(source="greenhouse", url="https://gh/1")
    assert deduplicate([aggregated, ats])[0].source == "greenhouse"


def test_deduplicate_preserves_distinct_jobs():
    a = make_job(title="Data Engineer", url="https://a")
    b = make_job(title="Analytics Engineer", url="https://b")
    assert len(deduplicate([a, b])) == 2


def _posting(city, title="Forward Deployed Engineer", company="ElevenLabs"):
    return make_job(url=f"https://x/{company}/{title}/{city}".replace(" ", "-"),
                    title=title, company=company, location=city)


def test_same_role_in_many_cities_collapses_to_one():
    """A company opening one role across a dozen countries is one opportunity."""
    jobs = [_posting(c) for c in
            ["London", "Paris", "Berlin", "Amsterdam", "Stockholm", "Madrid"]]

    result = deduplicate(jobs)

    assert len(result) == 1
    assert len(result[0].also_in) == 5


def test_the_kept_posting_is_a_city_we_have_data_for():
    """The survivor drives the cost-of-living estimate, so it must be known."""
    jobs = [_posting("Nowheresville"), _posting("Berlin"), _posting("Atlantis")]

    kept = deduplicate(jobs)[0]

    assert kept.location == "Berlin"
    assert sorted(kept.also_in) == ["Atlantis", "Nowheresville"]


def test_two_cities_stay_separate():
    """Two cities is a real choice between locations, not boilerplate spam."""
    jobs = [_posting("Paris"), _posting("Berlin")]
    assert len(deduplicate(jobs)) == 2


def test_different_roles_at_one_company_are_never_merged():
    jobs = [_posting(c, title="Data Engineer") for c in ["Paris", "Berlin", "Madrid"]]
    jobs += [_posting(c, title="Analytics Engineer") for c in ["Paris", "Berlin", "Madrid"]]

    result = deduplicate(jobs)

    assert len(result) == 2
    assert {j.title for j in result} == {"Data Engineer", "Analytics Engineer"}


def test_same_role_at_different_companies_is_never_merged():
    jobs = [_posting(c, company="Alpha") for c in ["Paris", "Berlin", "Madrid"]]
    jobs += [_posting(c, company="Beta") for c in ["Paris", "Berlin", "Madrid"]]

    assert len({j.company for j in deduplicate(jobs)}) == 2


def test_single_city_posting_has_no_also_in():
    assert deduplicate([_posting("Paris")])[0].also_in == []


def test_role_key_ignores_a_country_baked_into_the_title():
    """Ashby boards often append the country: "... - Software Engineer - Spain"."""
    a = _posting("Spain", title="Forward Deployed Engineer - Software Engineer - Spain")
    b = _posting("France", title="Forward Deployed Engineer - Software Engineer - France")

    assert _role_key(a) == _role_key(b)


def test_role_key_ignores_a_city_baked_into_the_title():
    a = _posting("Berlin", title="Senior Data Engineer - Berlin")
    b = _posting("Madrid", title="Senior Data Engineer - Madrid")

    assert _role_key(a) == _role_key(b)


def test_role_key_keeps_meaningful_title_segments():
    a = _posting("Paris", title="Data Engineer - Streaming")
    b = _posting("Paris", title="Data Engineer - Batch")

    assert _role_key(a) != _role_key(b)


def test_one_role_advertised_per_country_collapses():
    jobs = [_posting(c, title=f"Forward Deployed Engineer - Software Engineer - {c}")
            for c in ["Spain", "France", "Germany", "Italy", "Sweden"]]

    result = deduplicate(jobs)

    assert len(result) == 1
    assert len(result[0].also_in) == 4
