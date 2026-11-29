"""Batch 5's piece of page: a self-contained script, one tag in the page."""
import shutil
import subprocess
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src.database import Database
from src.desk.telegram_api import TelegramLinkSettings, add_routes

STATIC = Path(__file__).parent.parent / "src" / "desk" / "static"
PAGE = STATIC / "preferences.html"
SCRIPT = STATIC / "telegram-link.js"


async def test_the_script_is_served_as_javascript(tmp_path):
    app = web.Application()
    add_routes(app, Database(str(tmp_path / "t.db")), TelegramLinkSettings())
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/board/preferences/telegram-link.js")

        assert resp.status == 200
        assert resp.content_type == "application/javascript"


def test_the_page_loads_the_script_once_inside_its_markers():
    html = PAGE.read_text(encoding="utf-8")
    start = html.index("<!-- Telegram (batch 5): start")
    end = html.index("<!-- Telegram (batch 5): end -->")

    assert html.count('src="/board/preferences/telegram-link.js"') == 1
    assert start < html.index('src="/board/preferences/telegram-link.js"') < end
    assert 'id="telegram-link"' in html


def test_the_script_only_touches_its_own_block():
    js = SCRIPT.read_text(encoding="utf-8")

    assert 'getElementById("telegram-link")' in js
    assert "querySelector" not in js
    assert 'type = "button"' in js


@pytest.mark.skipif(shutil.which("node") is None,
                    reason="node missing: the script's syntax cannot be checked here")
def test_the_script_parses():
    done = subprocess.run(["node", "--check", str(SCRIPT)],
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
