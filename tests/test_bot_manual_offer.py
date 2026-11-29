"""An offer added from Telegram: the address sent to the bot, alone or after
/add, goes through the board's own « Add an offer » service."""
import pytest

from src import manual_offer
from src.bot import JobBot
from src.manual_offer import Draft, ManualOfferError
from tests.test_bot import (FakeContext, FakeLLM, FakeNotifier, FakeUpdate,
                            _test_profiles)
from tests.test_bot import db, finance, owner_user, users  # noqa: F401  (fixtures)

URL = "https://boards.greenhouse.io/acme/jobs/1"


class TextUpdate(FakeUpdate):
    def __init__(self, text, chat_id="42"):
        super().__init__(chat_id=chat_id)
        self.effective_message = type("Msg", (), {"text": text})()


@pytest.fixture
def bot(db, users, owner_user, tmp_path, finance):  # noqa: F811
    return JobBot(db=db, notifier=FakeNotifier(), llm=FakeLLM(), users=users,
                  letters_dir=str(tmp_path / "letters"), finance=finance,
                  prefs_for=_test_profiles)


@pytest.fixture
def page(monkeypatch):
    """The page at URL, read without the network."""
    reads = []

    async def fake_read(url, **kwargs):
        reads.append(url)
        return Draft(url=url, title="Data Engineer", company="Acme & Co",
                     location="Nantes", description="Python, dbt.",
                     found=manual_offer.FOUND_ATS)

    monkeypatch.setattr(manual_offer, "read_url", fake_read)
    return reads


def _private_ids(db, user_id):
    with db._conn() as conn:
        return [r["id"] for r in conn.execute(
            "SELECT id FROM jobs WHERE added_by = ?", (user_id,))]


async def test_a_shared_address_becomes_a_private_offer(bot, db, page, owner_user):
    """What a phone's share sheet sends: the page title, then the address."""
    await bot.on_text(TextUpdate(f"Data Engineer - Acme {URL}"), None)

    assert page == [URL]
    assert len(_private_ids(db, owner_user.id)) == 1
    reply = bot._notifier.texts[-1]
    assert "Data Engineer" in reply and "Acme &amp; Co" in reply


async def test_sending_it_twice_adds_it_once(bot, db, page, owner_user):
    await bot.on_text(TextUpdate(URL), None)
    await bot.cmd_add(TextUpdate(""), FakeContext(URL))

    assert len(_private_ids(db, owner_user.id)) == 1
    assert len(bot._notifier.texts) == 2


async def test_a_message_without_an_address_is_left_alone(bot, page):
    await bot.on_text(TextUpdate("merci !"), None)

    assert page == [] and bot._notifier.texts == []


async def test_add_alone_says_how_to_use_it(bot, page):
    await bot.cmd_add(TextUpdate(""), FakeContext())

    assert page == [] and "/add" in bot._notifier.texts[-1]


async def test_a_private_address_is_refused(bot, db, monkeypatch, owner_user):
    async def refuse(url, **kwargs):
        raise ManualOfferError("private")

    monkeypatch.setattr(manual_offer, "read_url", refuse)
    await bot.on_text(TextUpdate("http://192.168.1.1/admin"), None)

    assert _private_ids(db, owner_user.id) == []
    assert bot._notifier.texts  # told why, not silence


async def test_a_page_without_title_sends_back_to_the_board(bot, db, monkeypatch,
                                                            owner_user):
    async def empty(url, **kwargs):
        return Draft(url=url)

    monkeypatch.setattr(manual_offer, "read_url", empty)
    await bot.on_text(TextUpdate(URL), None)

    assert _private_ids(db, owner_user.id) == []
    assert "board" in bot._notifier.texts[-1]


async def test_an_unlinked_chat_adds_nothing(bot, db, page):
    await bot.on_text(TextUpdate(URL, chat_id="999"), None)

    assert page == [] and bot._notifier.texts == []
