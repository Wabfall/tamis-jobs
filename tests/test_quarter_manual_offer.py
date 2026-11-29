"""Quarter, project 2: adding an offer by hand from a URL."""
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from src import manual_offer
from src.database import Database
from src.desk.api import add_routes
from src.llm import Annotation, Usage
from src.personal_scoring import UserScores, rescore_user
from tests.conftest import make_job
from tests.scoring_fixtures import make_finance
from tests.user_fixtures import app_as, make_user


def _public_resolver(host):
    return [(None, None, None, None, ("93.184.216.34", 0))]


def _resolver_to(address):
    return lambda host: [(None, None, None, None, (address, 0))]


# --- URLs ----------------------------------------------------------------------

def test_canonical_drops_the_fragment_and_tracking_parameters():
    assert manual_offer.canonical(
        "HTTPS://Jobs.Example.com/offre/42?utm_source=li&id=7&fbclid=x#apply"
    ) == "https://jobs.example.com/offre/42?id=7"


@pytest.mark.parametrize("url", ["", "ftp://x.fr/a", "javascript:alert(1)",
                                 "file:///etc/passwd", "https:///nohost"])
def test_canonical_refuses_what_is_not_a_web_address(url):
    with pytest.raises(manual_offer.ManualOfferError) as e:
        manual_offer.canonical(url)
    assert e.value.code == "url"


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "192.168.1.1",
                                     "169.254.169.254", "::1", "fd00::1",
                                     "::ffff:127.0.0.1", "0.0.0.0"])
async def test_a_host_that_is_not_public_is_refused(address):
    with pytest.raises(manual_offer.ManualOfferError) as e:
        await manual_offer.ensure_public("x.test", resolver=_resolver_to(address))
    assert e.value.code == "private"


async def test_one_private_address_among_public_ones_is_enough_to_refuse():
    both = lambda host: [(None, None, None, None, ("93.184.216.34", 0)),
                         (None, None, None, None, ("10.0.0.1", 0))]
    with pytest.raises(manual_offer.ManualOfferError):
        await manual_offer.ensure_public("x.test", resolver=both)


async def test_read_url_refuses_a_private_target_before_any_request():
    class NoSession:
        def get(self, *a, **k):
            raise AssertionError("no request may leave")
    with pytest.raises(manual_offer.ManualOfferError):
        await manual_offer.read_url("http://intranet.local/x", session=NoSession(),
                                    resolver=_resolver_to("10.1.2.3"))


@pytest.mark.parametrize("url, api", [
    ("https://boards.greenhouse.io/algolia/jobs/4012345",
     "https://boards-api.greenhouse.io/v1/boards/algolia/jobs/4012345"),
    ("https://job-boards.greenhouse.io/doctolib/jobs/77",
     "https://boards-api.greenhouse.io/v1/boards/doctolib/jobs/77"),
    ("https://jobs.lever.co/mistral/0f1e-22", "https://api.lever.co/v0/postings/mistral/0f1e-22"),
    ("https://jobs.eu.lever.co/alan/abc", "https://api.eu.lever.co/v0/postings/alan/abc"),
    ("https://www.welcometothejungle.com/fr/companies/x/jobs/y", None),
])
def test_ats_offers_are_read_through_their_api(url, api):
    assert manual_offer.ats_api(url) == api


# --- pages ---------------------------------------------------------------------

_POSTING = {
    "@context": "https://schema.org", "@type": "JobPosting",
    "title": "Data Engineer &amp; Analytics",
    "hiringOrganization": {"@type": "Organization", "name": "Ouest-France"},
    "jobLocation": {"@type": "Place", "address": {
        "addressLocality": "Rennes", "addressCountry": "FR"}},
    "employmentType": ["FULL_TIME"],
    "description": "<p>Construire des <b>pipelines</b>.</p>",
}


def test_a_jsonld_job_posting_gives_the_draft():
    html = ('<html><head><script type="application/ld+json">'
            + json.dumps({"@graph": [{"@type": "WebPage"}, _POSTING]})
            + "</script></head></html>")
    draft = manual_offer.parse_page("https://x.fr/o", html)
    assert (draft.title, draft.company, draft.location, draft.found) == (
        "Data Engineer & Analytics", "Ouest-France", "Rennes, FR", "jsonld")
    assert draft.description == "Construire des pipelines ."
    assert draft.contract == "permanent"


def test_a_contractor_posting_is_a_mission():
    posting = dict(_POSTING, employmentType="CONTRACTOR")
    html = f'<script type="application/ld+json">{json.dumps(posting)}</script>'
    assert manual_offer.parse_page("https://x.fr", html).contract == "contractor"


def test_without_jsonld_the_page_titles_prefill_the_form():
    html = ('<meta property="og:title" content="Lead Data — Alan">'
            '<meta property="og:site_name" content="Alan"><title>ignored</title>')
    draft = manual_offer.parse_page("https://x.fr", html)
    assert (draft.title, draft.company, draft.found) == ("Lead Data — Alan", "Alan", "page")


def test_a_page_with_nothing_gives_an_empty_draft():
    assert manual_offer.parse_page("https://x.fr", "<p>rien</p>").found == "none"


def test_broken_jsonld_is_skipped_not_fatal():
    html = ('<script type="application/ld+json">{oops</script>'
            '<title>Data Engineer</title>')
    assert manual_offer.parse_page("https://x.fr", html).title == "Data Engineer"


# --- saving --------------------------------------------------------------------

class _LLM:
    def __init__(self):
        self.annotated = []

    async def annotate_job(self, job):
        self.annotated.append(job.id)
        return (Annotation(summary="Pipelines.", language_required="fr",
                           role_family="data_eng", technologies=["Python"]),
                Usage(1000, 200, 0.001))

    async def refine_job(self, job, **kwargs):
        return None, Usage(0, 0, 0.0)


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "m.db"))


_FIELDS = {"title": "Data Engineer", "company": "Petite Boîte",
           "location": "Nantes", "description": "Python, dbt, Airflow.",
           "contract": "permanent"}


def _owner(db):
    from src.users import UserRepository
    return UserRepository(db).get(1)


async def test_a_manual_offer_is_annotated_rated_and_private(db):
    other = make_user(db)
    llm = _LLM()
    finance = make_finance()
    job_id, created = await manual_offer.add(
        db, llm, _owner(db), "https://petiteboite.fr/jobs/1?utm_source=x",
        manual_offer.clean_fields(_FIELDS), finance=finance, search=None)

    assert created and llm.annotated == [job_id]
    job = db.get_by_id(job_id)
    assert job.source == "manual" and job.url == "https://petiteboite.fr/jobs/1"
    assert UserScores(db).one(1, job_id) is not None

    # The other account never gets it: not in its stock, not in its board.
    rescore_user(db, other.id, finance)
    assert UserScores(db).one(other.id, job_id) is None
    assert job_id not in {j.id for j in db.get_open_retained_jobs()}
    assert job_id in {j.id for j in db.get_open_retained_jobs(visible_to=1)}
    assert job_id not in {j.id for j, _, _ in db.get_board(user_id=other.id)}
    assert job_id in {j.id for j, _, _ in UserScores(db).board(1)}
    assert job_id not in {j.id for j in db.get_top(limit=50)}
    assert job_id not in {c["job_id"] for c in db.get_mail_candidates(user_id=other.id)}


async def test_an_offer_already_collected_is_reused_not_duplicated(db):
    collected = make_job(url="https://boards.greenhouse.io/algolia/jobs/1", score=80)
    db.save(collected, filter_reason=None)
    job_id, created = await manual_offer.add(
        db, _LLM(), _owner(db), collected.url,
        manual_offer.clean_fields(_FIELDS), finance=make_finance(), search=None)
    assert (job_id, created) == (collected.id, False)


async def test_another_accounts_manual_offer_is_not_reused(db):
    other = make_user(db)
    first, _ = await manual_offer.add(
        db, None, other, "https://x.fr/1", manual_offer.clean_fields(_FIELDS),
        finance=make_finance(), search=None)
    second, created = await manual_offer.add(
        db, None, _owner(db), "https://x.fr/1", manual_offer.clean_fields(_FIELDS),
        finance=make_finance(), search=None)
    assert created and second != first


async def test_without_budget_the_offer_keeps_a_local_score(db, monkeypatch):
    monkeypatch.setattr("src.budget.can_spend", lambda *a, **k: False)
    llm = _LLM()
    job_id, _ = await manual_offer.add(
        db, llm, _owner(db), "https://x.fr/2", manual_offer.clean_fields(_FIELDS),
        finance=make_finance(), search=None)
    assert llm.annotated == []
    assert UserScores(db).one(1, job_id) is not None


def test_title_and_company_are_required():
    with pytest.raises(manual_offer.ManualOfferError):
        manual_offer.clean_fields({**_FIELDS, "company": "  "})


# --- routes --------------------------------------------------------------------

@pytest.fixture
async def board(tmp_path):
    db = Database(str(tmp_path / "api.db"))
    app = app_as(db)
    add_routes(app, db, finance=make_finance(), llm=_LLM())
    async with TestClient(TestServer(app)) as client:
        yield client, db


async def test_reading_drafts_and_says_when_the_offer_is_known(board, monkeypatch):
    client, db = board

    async def fake_read(url, **kwargs):
        return manual_offer.Draft(url=manual_offer.canonical(url), title="T",
                                  company="C", found="jsonld")
    monkeypatch.setattr(manual_offer, "read_url", fake_read)
    resp = await client.post("/board/api/manual/read", json={"url": "https://x.fr/a"})
    assert resp.status == 200
    payload = await resp.json()
    assert payload["draft"]["title"] == "T" and payload["existing"] is None


async def test_reading_a_private_address_is_refused_with_a_reason(board):
    client, _ = board
    resp = await client.post("/board/api/manual/read",
                             json={"url": "http://127.0.0.1:8081/board/api/jobs"})
    assert resp.status == 400
    assert (await resp.json())["code"] == "private"


async def test_adding_as_already_sent_files_the_application(board):
    client, db = board
    resp = await client.post("/board/api/manual", json={
        **_FIELDS, "url": "https://x.fr/3", "status": "sent",
        "sent_on": "2026-11-02", "channel": "referral"})
    assert resp.status == 200
    job_id = (await resp.json())["id"]
    application = db.get_application(job_id, user_id=1)
    assert application["status"] == "sent" and application["channel"] == "referral"
    assert application["events"][0]["at"].startswith("2026-11-02")
    listing = await (await client.get("/board/api/jobs")).json()
    assert job_id in {row["id"] for row in listing["jobs"]}


async def test_a_future_sending_date_or_an_unknown_channel_is_refused(board):
    client, _ = board
    for extra in ({"sent_on": "2999-01-01"}, {"channel": "pigeon"}):
        resp = await client.post("/board/api/manual", json={
            **_FIELDS, "url": "https://x.fr/4", "status": "sent", **extra})
        assert resp.status == 400
