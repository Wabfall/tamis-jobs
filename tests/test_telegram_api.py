"""Telegram linking on the web side.

aiohttp's TestClient/TestServer, not pytest-aiohttp: pytest.ini declares
asyncio_mode = auto with pytest-asyncio, and the two plugins fight over the
event loop.
"""
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src.auth.tokens import OneTimeTokens
from src.database import Database
from src.desk.telegram_api import TelegramLinkSettings, add_routes
from src.telegram_link import LinkOutcome, redeem_link
from src.users import UserRepository
from tests.telegram_fixtures import member


def _logged_in_as(users, user_id):
    """Stands in for batch 1's middleware: the user is reread on every request,
    as session resolution would do."""
    @web.middleware
    async def _mw(request, handler):
        request["user"] = users.get(user_id)
        request["impersonator"] = None
        return await handler(request)
    return _mw


@pytest.fixture
async def page(tmp_path):
    db = Database(str(tmp_path / "api.db"))
    users = UserRepository(db)
    alice = member(users, "alice@example.com")
    settings = TelegramLinkSettings(bot_username="JobHunterBot")
    app = web.Application(middlewares=[_logged_in_as(users, alice.id)])
    add_routes(app, db, settings)
    async with TestClient(TestServer(app)) as client:
        yield client, db, users, alice, settings


async def test_the_button_gets_a_deep_link_valid_fifteen_minutes(page):
    client, *_ = page

    resp = await client.post("/board/api/telegram/link")

    assert resp.status == 200
    link = await resp.json()
    assert link["url"].startswith("https://t.me/JobHunterBot?start=")
    rest = datetime.fromisoformat(link["expires_at"]) - datetime.now(timezone.utc)
    assert timedelta(minutes=14) < rest <= timedelta(minutes=15)


async def test_the_link_links_the_account_that_asked_for_it(page):
    client, db, users, alice, _ = page
    link = await (await client.post("/board/api/telegram/link")).json()
    token = parse_qs(urlparse(link["url"]).query)["start"][0]

    outcome, _ = redeem_link(users, OneTimeTokens(db), token, "77")

    assert outcome is LinkOutcome.LINKED
    assert users.get(alice.id).telegram_chat_id == "77"


async def test_each_click_gets_a_fresh_token(page):
    client, *_ = page

    one = await (await client.post("/board/api/telegram/link")).json()
    two = await (await client.post("/board/api/telegram/link")).json()

    assert one["url"] != two["url"]


async def test_no_link_before_the_bot_knows_its_name(page):
    """The web server starts before Telegram: as long as getMe has not
    answered, a link to a bot without a name would lead nowhere."""
    client, _, _, _, settings = page
    settings.bot_username = None

    resp = await client.post("/board/api/telegram/link")

    assert resp.status == 503
    assert "error" in await resp.json()


async def test_the_state_says_unlinked_then_linked(page):
    client, _, users, alice, _ = page

    before = await (await client.get("/board/api/telegram/link")).json()
    users.set_chat_id(alice.id, "77")
    after = await (await client.get("/board/api/telegram/link")).json()

    assert before == {"linked": False}
    assert after == {"linked": True}


async def test_unlinking_forgets_the_chat(page):
    client, _, users, alice, _ = page
    users.set_chat_id(alice.id, "77")

    resp = await client.delete("/board/api/telegram/link")

    assert resp.status == 200
    assert await resp.json() == {"linked": False}
    assert users.get(alice.id).telegram_chat_id is None
