"""The board alone, locally: python -m scripts.dev_board

Auth, jobs, prospecting, opportunities, preferences (preview included), admin.
No Telegram, no scheduler, no model: `src.main` stops without a real
`TELEGRAM_TOKEN`, and nothing here needs a key. Pages that would call the
model (prospect search) answer that it is missing.

Environment variables, all optional:

- `CONFIG_PATH` (config.yml), `PROFILE_PATH` (config/profile.yaml),
  `DEV_DB` (data/jobs.db): a copy of the production database makes a
  realistic board; a missing database is created empty.
- `OWNER_EMAIL` and `OWNER_PASSWORD_HASH`, as in production; or
  `DEV_PASSWORD`, in clear, hashed at startup (12 characters at least), with
  `OWNER_EMAIL` defaulting to `dev@localhost`.
- `DEV_BIND_HOST` (127.0.0.1) and `DEV_PORT` (8081). In Docker, the
  container listens on 0.0.0.0 and `docker-compose.dev.yml` only publishes
  the port on the host's 127.0.0.1.

The session cookie is `Secure`: browsers accept it on http://localhost and
http://127.0.0.1, not on another address over http.
"""
import asyncio
import logging
import os
from pathlib import Path

import yaml
from aiohttp import web

from src import search_plan, source_monitor
from src.auth.middleware import auth_middleware
from src.auth.pages import add_routes as add_auth_routes
from src.auth.passwords import hash_password
from src.config import load_config
from src.database import Database
from src.desk.admin_api import add_routes as add_admin_routes
from src.desk.api import add_routes as add_board_routes
from src.desk.session_api import add_routes as add_session_routes
from src.desk.telegram_api import TelegramLinkSettings
from src.desk.telegram_api import add_routes as add_telegram_routes
from src.i18n.web import language_middleware
from src.user_prefs import ensure_owner_preferences
from src.users import ensure_owner

logger = logging.getLogger("dev_board")

# `config.yml` interpolates these variables; the board alone does not use them.
_UNUSED_SECRETS = ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID")


def owner_env(env) -> dict:
    """Account #1's environment, with `DEV_PASSWORD` turned into a hash."""
    out = dict(env)
    if out.get("DEV_PASSWORD") and not out.get("OWNER_PASSWORD_HASH"):
        out["OWNER_PASSWORD_HASH"] = hash_password(out["DEV_PASSWORD"])
        out.setdefault("OWNER_EMAIL", "dev@localhost")
    return out


def build_app(db: Database, config, profile: dict | None) -> web.Application:
    """The board routes of `src.main`, without anything that talks outside."""
    app = web.Application(middlewares=[auth_middleware, language_middleware])
    app.router.add_get("/health", lambda request: web.Response(text="ok"))
    add_auth_routes(app, db)
    add_board_routes(app, db, None, profile=profile,
                     cities=tuple(config.finance.cities),
                     finance=config.finance,
                     collect=search_plan.settings_from_config(config),
                     multi_user_scoring=config.search.multi_user_scoring)
    add_session_routes(app, db)
    # The sources as `src.main` builds them, for the monitoring section:
    # building one sends no request.
    from src.main import build_sources
    add_admin_routes(app, db, collect=search_plan.settings_from_config(config),
                     multi_user=config.search.multi_user_scoring,
                     sources=build_sources(config),
                     boards=source_monitor.declared_boards(config))
    # Without a bot, Telegram linking answers that it is unavailable.
    add_telegram_routes(app, db, TelegramLinkSettings())
    return app


async def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for name in _UNUSED_SECRETS:
        os.environ.setdefault(name, "dev-without-telegram")
    config = load_config(os.getenv("CONFIG_PATH", "config.yml"))
    db_path = Path(os.getenv("DEV_DB", "data/jobs.db"))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = Database(str(db_path), listing_max_days=config.search.listing_max_days)
    logger.info("%s", ensure_owner(db, owner_env(os.environ)))

    profile_path = Path(os.getenv("PROFILE_PATH", "config/profile.yaml"))
    profile = None
    if profile_path.exists():
        profile = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
        ensure_owner_preferences(
            db, config, yaml.dump(profile, allow_unicode=True, sort_keys=False))
    else:
        logger.info("no %s: opportunities without a profile", profile_path)

    runner = web.AppRunner(build_app(db, config, profile))
    await runner.setup()
    host = os.getenv("DEV_BIND_HOST", "127.0.0.1")
    port = int(os.getenv("DEV_PORT", "8081"))
    await web.TCPSite(runner, host, port).start()
    logger.info("local board on http://localhost:%s/board (database %s)", port, db_path)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
