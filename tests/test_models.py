from tests.conftest import make_job


def test_id_is_stable_across_instances():
    assert make_job().id == make_job().id


def test_id_differs_when_url_differs():
    a = make_job(url="https://example.com/1")
    b = make_job(url="https://example.com/2")
    assert a.id != b.id


def test_id_differs_when_source_differs():
    a = make_job(source="greenhouse")
    b = make_job(source="ashby")
    assert a.id != b.id


def test_defaults_are_empty_not_none_for_risks():
    assert make_job().risks == []


def test_risks_lists_are_not_shared_between_instances():
    a = make_job()
    b = make_job()
    a.risks.append("x")
    assert b.risks == []
