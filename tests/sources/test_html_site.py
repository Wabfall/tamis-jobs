import pytest

from src.sources.html_site import HtmlSiteSource

PAGE = """
<div class="card">
  <a href="https://fr.indeed.com/viewjob?jk=abc&#038;from=app">
    <h3 class="h5">Site Reliability Engineer (SRE)</h3>
  </a>
  <p><div class="cc-job-snippet"><strong>Permanent</strong> Remote (France)
  Role overview: run the platform.</div></p>
</div>
<div class="card">
  <a href="https://fr.indeed.com/viewjob?jk=def"><h3 class="h5">Data Engineer</h3></a>
  <p><div class="cc-job-snippet">Build the pipelines.</div></p>
</div>
"""

PATTERN = r'<a href="(?P<url>[^"]+)"[^>]*>\s*<h3[^>]*>(?P<title>[^<]+)</h3>'
SNIPPET = r'<div class="cc-job-snippet">.*?</div>'


def source(**kwargs):
    base = dict(company="Clever Cloud", url="https://www.clever.cloud/jobs/",
                pattern=PATTERN, theme="prestige", location="France",
                country="FR", snippet_pattern=SNIPPET)
    base.update(kwargs)
    return HtmlSiteSource(**base)


def test_parses_each_opening():
    jobs = source()._parse(list(source()._pattern.finditer(PAGE)), PAGE)

    assert [j.title for j in jobs] == [
        "Site Reliability Engineer (SRE)", "Data Engineer"
    ]


def test_maps_company_and_location_from_the_config():
    """The page states neither, so the config is the only source of truth."""
    job = source()._parse(list(source()._pattern.finditer(PAGE)), PAGE)[0]

    assert job.company == "Clever Cloud"
    assert job.country == "FR"
    assert job.board == "clever-cloud"
    assert job.source == "html"


def test_html_entities_in_the_url_are_decoded():
    """&#038; in an href is an ampersand; left encoded the link 404s."""
    job = source()._parse(list(source()._pattern.finditer(PAGE)), PAGE)[0]

    assert "&#038;" not in job.url
    assert "jk=abc&from=app" in job.url


def test_snippets_are_matched_by_position():
    jobs = source()._parse(list(source()._pattern.finditer(PAGE)), PAGE)

    assert "run the platform" in jobs[0].description
    assert "Build the pipelines" in jobs[1].description
    assert "<div" not in jobs[0].description


def test_a_missing_snippet_costs_a_description_not_a_wrong_one():
    src = source(snippet_pattern=r'<div class="absent">.*?</div>')
    jobs = src._parse(list(src._pattern.finditer(PAGE)), PAGE)

    assert all(j.description == "" for j in jobs)


def test_remote_is_inferred_from_the_configured_location():
    src = source(location="Remote (France)")
    job = src._parse(list(src._pattern.finditer(PAGE)), PAGE)[0]

    assert job.remote is True


@pytest.mark.asyncio
async def test_a_pattern_matching_nothing_raises(monkeypatch):
    """A redesign must reach the health report, not pass for a quiet quarter.

    An empty result and a broken pattern look identical from here, so the
    more likely of the two is assumed.
    """
    src = source()

    async def empty_page(url):
        return "<html><body>Nous recrutons bientot.</body></html>"

    monkeypatch.setattr(src, "_get_text", empty_page)

    with pytest.raises(RuntimeError, match="page has probably changed"):
        await src.fetch()


@pytest.mark.asyncio
async def test_a_dead_page_raises(monkeypatch):
    src = source()

    async def boom(url):
        raise RuntimeError("HTTP 404 for https://www.clever.cloud/jobs/")

    monkeypatch.setattr(src, "_get_text", boom)

    with pytest.raises(RuntimeError, match="404"):
        await src.fetch()


def test_entries_missing_a_title_or_a_url_are_dropped():
    page = '<a href=""><h3></h3></a>'
    src = source()

    assert src._parse(list(src._pattern.finditer(page)), page) == []
