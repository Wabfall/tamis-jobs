# tests/test_admin_wiring.py
"""Safeguard: the admin and the session are mounted on the bot's server.

Reads the source, like tests/test_no_public_bind.py: `main()` does not run in
tests, and an omission here would break no other test — the banner would look
for /board/api/me and fall silent.
"""
from pathlib import Path

SOURCE = Path("src/main.py").read_text(encoding="utf-8")


def test_the_admin_and_session_routes_are_mounted():
    assert "add_admin_routes(app, db" in SOURCE
    # The admin page's search plan (batch 5).
    assert "collect=collect_settings" in SOURCE
    assert "add_session_routes(app, db)" in SOURCE


def test_the_production_app_mounts_session_authentication():
    assert "from src.auth.middleware import auth_middleware" in SOURCE
    assert "from src.auth.pages import add_routes as add_auth_routes" in SOURCE
    assert ("web.Application(middlewares=[auth_middleware, language_middleware])"
            in SOURCE)
    assert "add_auth_routes(app, db)" in SOURCE
    assert "ensure_owner(db, os.environ)" in SOURCE
