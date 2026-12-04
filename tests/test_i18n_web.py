"""The interface language on the web: pages, scripts, API messages."""
import re
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src.auth.middleware import auth_middleware
from src.auth.pages import add_routes as add_auth_routes
from src.database import Database
from src.desk.api import add_routes as add_board_routes
from src.desk.admin_api import add_routes as add_admin_routes
from src.i18n.web import render_page
from src.users import UserRepository
from tests.user_fixtures import app_as, make_user

ROOT = Path(__file__).resolve().parent.parent
PAGES = sorted([*(ROOT / "src" / "desk" / "static").glob("*.html"),
                *(ROOT / "src" / "auth" / "static").glob("*.html")])


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "i18n.db"))


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
@pytest.mark.parametrize("language", ["fr", "en"])
def test_every_page_renders_without_markers(page, language):
    html = render_page(page, language)

    assert "{{" not in html
    assert f'<html lang="{language}"' in html


def test_the_french_page_is_french_and_the_english_one_english():
    login = ROOT / "src" / "auth" / "static" / "login.html"

    assert "<h1>Connexion</h1>" in render_page(login, "fr")
    assert "<h1>Sign in</h1>" in render_page(login, "en")


def test_translations_are_escaped():
    page = ROOT / "src" / "desk" / "static" / "preferences.html"

    assert "Alerts &amp; email" in render_page(page, "en")
    assert "&amp;" in render_page(page, "fr")
    assert "{{" not in render_page(page, "fr")


async def _client(app):
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


async def test_the_sign_in_page_follows_the_browser_then_the_cookie(db):
    app = web.Application(middlewares=[auth_middleware])
    add_auth_routes(app, db)
    add_board_routes(app, db)
    client = await _client(app)
    try:
        english = await client.get("/board/login",
                                   headers={"Accept-Language": "en-US,en"})
        assert "<h1>Sign in</h1>" in await english.text()
        assert english.headers["Content-Language"] == "en"

        switch = await client.get("/board/language/fr?next=/board/login",
                                  allow_redirects=False)
        assert switch.status == 303
        assert switch.headers["Location"] == "/board/login"
        assert switch.cookies["lang"].value == "fr"

        french = await client.get("/board/login", headers={
            "Accept-Language": "en-US,en", "Cookie": "lang=fr"})
        assert "<h1>Connexion</h1>" in await french.text()
    finally:
        await client.close()


async def test_the_language_switch_never_redirects_off_the_board(db):
    app = web.Application(middlewares=[auth_middleware])
    add_auth_routes(app, db)
    add_board_routes(app, db)
    client = await _client(app)
    try:
        resp = await client.get("/board/language/en?next=//evil.example",
                                allow_redirects=False)
        assert resp.headers["Location"] == "/board/login"
    finally:
        await client.close()


async def test_the_script_carries_the_catalog_of_the_language(db):
    app = web.Application(middlewares=[auth_middleware])
    add_auth_routes(app, db)
    add_board_routes(app, db)
    client = await _client(app)
    try:
        french = await (await client.get(
            "/board/i18n.js", headers={"Accept-Language": "fr"})).text()
        english = await (await client.get(
            "/board/i18n.js", headers={"Accept-Language": "en"})).text()
    finally:
        await client.close()

    assert '"lang": "fr"' in french and '"Mes attentes"' in french
    assert '"lang": "en"' in english and '"messages": {}' in english
    assert "window.t = t;" in english


async def test_the_account_language_beats_the_browser(db):
    user = make_user(db, "en@example.com", "En")
    UserRepository(db).set_language(user.id, "en")
    app = app_as(db, user.id)
    add_board_routes(app, db)
    client = await _client(app)
    try:
        page = await client.get("/board", headers={"Accept-Language": "fr"})
        assert "<title>Offers — My board</title>" in await page.text()
    finally:
        await client.close()


async def test_an_admin_viewing_as_keeps_their_own_language(db):
    admin = make_user(db, "admin@example.com", "Admin", admin=True)
    member = make_user(db, "member@example.com", "Member")
    UserRepository(db).set_language(admin.id, "en")
    app = app_as(db, member.id, impersonator_id=admin.id)
    add_board_routes(app, db)
    client = await _client(app)
    try:
        page = await client.get("/board")
        assert "<title>Offers — My board</title>" in await page.text()
    finally:
        await client.close()


async def test_validation_messages_follow_the_reader(db):
    user = make_user(db, "en@example.com", "En")
    app = app_as(db, user.id)
    add_board_routes(app, db)
    client = await _client(app)
    try:
        french = await client.put("/board/api/preferences",
                                  json={"countries": []},
                                  headers={"Accept-Language": "fr"})
        english = await client.put("/board/api/preferences",
                                   json={"countries": []},
                                   headers={"Accept-Language": "en"})
        assert (await french.json())["message"] == "Au moins un pays."
        assert (await english.json())["message"] == "At least one country."
    finally:
        await client.close()


async def test_the_options_of_the_page_are_translated(db):
    user = make_user(db, "en@example.com", "En")
    app = app_as(db, user.id)
    add_board_routes(app, db)
    client = await _client(app)
    try:
        french = await (await client.get(
            "/board/api/preferences", headers={"Accept-Language": "fr"})).json()
        english = await (await client.get(
            "/board/api/preferences", headers={"Accept-Language": "en"})).json()
    finally:
        await client.close()

    assert french["options"]["family_labels"]["autre"] == "Autre"
    assert english["options"]["family_labels"]["autre"] == "Other"
    assert french["options"]["sectors"]["musique"] == "Musique"
    assert english["options"]["sectors"]["musique"] == "Music"
    assert french["options"]["countries"]["ES"]["label"] == "Espagne"
    assert english["options"]["countries"]["ES"]["label"] == "Spain"
    assert english["options"]["languages"]["de"] == "German"
    assert french["options"]["skill_levels"]["working"] == "Autonome"
    assert english["options"]["skill_levels"]["working"] == "Independent"
    assert french["options"]["levels"]["internship"] == "Stage"
    assert french["options"]["levels"]["apprenticeship"] == "Alternance"
    assert re.match(r"^[A-Z]", english["options"]["levels"]["confirme"])


async def test_the_admin_page_is_translated(db):
    admin = make_user(db, "admin@example.com", "Admin", admin=True)
    app = app_as(db, admin.id)
    add_admin_routes(app, db)
    client = await _client(app)
    try:
        page = await client.get("/board/admin", headers={"Accept-Language": "en"})
        assert "<h2>Accounts</h2>" in await page.text()
    finally:
        await client.close()
