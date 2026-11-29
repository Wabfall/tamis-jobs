"""Batch 5 wiring safeguards, read in main.py's source.

main() opens Telegram and two sockets: it does not run in tests. Each function
it assembles is tested elsewhere; these lines only check that it assembles
them.
"""
from pathlib import Path

SOURCE = Path("src/main.py").read_text(encoding="utf-8")


def test_the_notifier_is_no_longer_pinned_to_one_chat():
    assert "chat_id=config.telegram.chat_id" not in SOURCE
    assert "TelegramNotifier(bot=telegram_app.bot)" in SOURCE


def test_the_owner_is_seeded_from_the_legacy_chat_id():
    assert "seed_owner_chat_id(db, users, config.telegram.chat_id)" in SOURCE


def test_the_bot_username_comes_from_get_me():
    assert "link_settings.bot_username = telegram_app.bot.username" in SOURCE


def test_the_cycle_and_the_weekly_report_go_through_the_admin_channel():
    assert "CycleChannel(" in SOURCE
    assert "send_health_report(cycle_channel" in SOURCE


def test_alerts_and_digests_follow_the_flag():
    assert "send_personal_alerts(" in SOURCE
    assert "run_digest(" in SOURCE
    assert "legacy_digest=send_daily_digest" in SOURCE


def test_the_link_route_is_mounted():
    assert "add_telegram_routes(app, db, link_settings)" in SOURCE
