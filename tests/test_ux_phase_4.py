"""UX phase 4: the installable app (manifest, worker, icons). The CV import
that prefills "My expectations" is Pro: pro/pro_tests/test_cv_import.py."""
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from src import llm_usage
from src.auth.middleware import is_public
from src.database import Database
from src.desk.api import add_routes, manifest_body
from tests.user_fixtures import app_as

async def _client(db, llm):
    app = app_as(db)
    add_routes(app, db, llm=llm)
    return TestClient(TestServer(app))


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "ux4.db"))


# --- the installable app ------------------------------------------------------

PUBLIC = ["/board/manifest.webmanifest", "/board/sw.js", "/board/offline",
          "/board/icon-192.png", "/board/icon-512.png",
          "/board/icon-maskable-512.png", "/board/apple-touch-icon.png",
          "/board/favicon-32.png"]


@pytest.mark.parametrize("path", PUBLIC)
def test_the_app_files_are_public(path):
    assert is_public(path)


def test_the_api_stays_private():
    assert not is_public("/board/api/jobs")
    assert not is_public("/board/board.js")


async def test_the_app_files_are_served(db):
    async with await _client(db, None) as client:
        for path in PUBLIC:
            response = await client.get(path)
            assert response.status == 200, path
        manifest = await (await client.get("/board/manifest.webmanifest")).text()
        worker = await client.get("/board/sw.js")

    body = json.loads(manifest)
    # `/board` itself (the offers) must be inside the app.
    assert body["scope"] == "/board" and body["start_url"].startswith("/board")
    assert worker.headers["Service-Worker-Allowed"] == "/board"
    assert body["display"] == "standalone"
    sizes = {(i["sizes"], i.get("purpose", "any")) for i in body["icons"]}
    assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= sizes
    assert worker.headers["Content-Type"].startswith("application/javascript")
    assert worker.headers["Cache-Control"] == "no-cache"


def test_the_manifest_speaks_the_readers_language():
    from src.i18n.web import _CURRENT

    token = _CURRENT.set("fr")
    try:
        body = manifest_body("fr")
    finally:
        _CURRENT.reset(token)
    assert body["lang"] == "fr"
    assert body["shortcuts"][0]["name"] == "Offres à noter"


def test_the_worker_caches_no_account_data():
    """Only the offline page and its icon: a cached script or API answer
    would outlive a deploy or a sign-out."""
    from pathlib import Path

    worker = Path("src/desk/static/sw.js").read_text()
    assert 'var KEEP = [OFFLINE, "/board/icon-192.png"];' in worker
    assert "/board/api" not in worker
    assert 'request.mode !== "navigate"' in worker
    assert 'if (request.method !== "GET") return;' in worker


def test_every_signed_in_page_links_the_manifest():
    from pathlib import Path

    for page in Path("src/desk/static").glob("*.html"):
        if page.name == "offline.html":
            continue
        assert '<link rel="manifest" href="/board/manifest.webmanifest">' in page.read_text(), page.name


def test_the_cv_purpose_is_counted_and_capped():
    from src import budget

    assert "cv" in llm_usage.PURPOSES
    assert budget.HOURLY_LIMITS["cv"] == 5
