"""Changing pages: the board's files are versioned and kept by the browser,
the theme and the fonts come before the first paint (no unstyled flash)."""
import re

import pytest
from aiohttp.test_utils import TestClient, TestServer

from src.database import Database
from src.desk.api import add_routes
from src.i18n.web import asset_version
from tests.user_fixtures import app_as, make_user


@pytest.fixture
async def client(tmp_path):
    db = Database(str(tmp_path / "a.db"))
    user = make_user(db, "m@exemple.fr", "Membre")
    app = app_as(db, user.id)
    add_routes(app, db, letters_dir=str(tmp_path / "letters"))
    async with TestClient(TestServer(app)) as c:
        yield c


async def test_pages_version_their_files_but_not_the_language_script(client):
    page = await (await client.get("/board")).text()
    version = asset_version()
    assert f'href="/board/design-system.css?v={version}"' in page
    assert f'src="/board/board.js?v={version}"' in page
    assert f'src="/board/i18n.js?lang=fr&amp;v={version}"' in page


async def test_the_language_script_is_kept_per_language(client):
    fr = await client.get(f"/board/i18n.js?lang=fr&v={asset_version()}")
    en = await client.get(f"/board/i18n.js?lang=en&v={asset_version()}")
    assert "immutable" in fr.headers["Cache-Control"]
    assert '"lang": "fr"' in await fr.text() and '"lang": "en"' in await en.text()
    assert (await client.get("/board/i18n.js")).headers["Cache-Control"] == "no-cache"


async def test_theme_and_fonts_come_before_the_stylesheets(client):
    page = await (await client.get("/board/account")).text()
    head = page[:page.index("</head>")]
    first_sheet = head.index('rel="stylesheet"')
    assert head.index("tj-theme") < first_sheet
    assert head.index('rel="preload" href="/board/SpaceGrotesk.woff2"') < first_sheet


async def test_versioned_files_and_fonts_are_kept_others_revalidated(client):
    kept = await client.get(f"/board/design-system.css?v={asset_version()}")
    assert "immutable" in kept.headers["Cache-Control"]
    font = await client.get("/board/SpaceGrotesk.woff2")
    assert "immutable" in font.headers["Cache-Control"]
    plain = await client.get("/board/design-system.css")
    assert plain.headers["Cache-Control"] == "no-cache"


async def test_every_versioned_url_is_served(client):
    page = await (await client.get("/board/preferences")).text()
    for url in re.findall(r'(?:href|src)="(/board/[^"]+\?v=[^"]+)"', page):
        bare = url.split("?")[0]
        assert (await client.get(url)).status == (await client.get(bare)).status, url


async def test_pages_say_whose_they_are_for_the_cache(client):
    # runtime.js keys its copies by this marker: another account (or "view
    # as") in the same browser never sees the previous one's data.
    page = await (await client.get("/board")).text()
    assert re.search(r'<meta name="tj-who" content="\d+">', page)
