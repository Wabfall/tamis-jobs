"""Linking a Telegram account to a user, through a single-use token.

The journey: /preferences asks for a link (`issue_link`), the user opens it,
Telegram sends "/start <token>" to the bot, which exchanges it here
(`redeem_link`). The token is the only proof that this chat belongs to this
account: the bot only sees a chat_id.
"""
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from enum import Enum

from src.users import OWNER_USER_ID, User

logger = logging.getLogger(__name__)

TELEGRAM_PURPOSE = "telegram"

# Fifteen minutes: the time to open Telegram on one's phone, not the time a
# link forgotten in a history stays usable by someone else.
LINK_TTL = timedelta(minutes=15)


class LinkOutcome(Enum):
    LINKED = "linked"        # the chat is now the account's
    ALREADY = "already"      # it already was
    TAKEN = "taken"          # another account holds it
    INVALID = "invalid"      # unknown, already used or expired token
    INACTIVE = "inactive"    # the token's account is deactivated or deleted


def issue_link(tokens, user: User, bot_username: str, *,
               now: datetime | None = None) -> dict:
    """The link to open, and the time it stops being valid.

    The returned time is computed here for display; the authoritative one is
    the one OneTimeTokens writes to the database at the same moment.
    """
    now = now or datetime.now(timezone.utc)
    token = tokens.issue(TELEGRAM_PURPOSE, user_id=user.id,
                         created_by=user.id, ttl=LINK_TTL)
    return {
        "url": f"https://t.me/{bot_username}?start={token}",
        "expires_at": (now + LINK_TTL).isoformat(timespec="seconds"),
    }


def redeem_link(users, tokens, token: str,
                chat_id: str) -> tuple[LinkOutcome, User | None]:
    """Exchanges a token for linking this chat. Never raises.

    The token is consumed before any check, even if linking is then refused: it
    is single-use by nature, and a refusal that left it valid would allow
    replaying it from another chat.
    """
    row = tokens.consume(token, TELEGRAM_PURPOSE)
    if row is None:
        return LinkOutcome.INVALID, None

    target_id = row.get("user_id")
    target = users.get(target_id) if target_id is not None else None
    if target is None or not target.is_active:
        return LinkOutcome.INACTIVE, None

    holder = users.get_by_chat_id(chat_id)
    if holder is not None:
        if holder.id == target.id:
            return LinkOutcome.ALREADY, holder
        return LinkOutcome.TAKEN, None

    try:
        users.set_chat_id(target.id, chat_id)
    except (sqlite3.IntegrityError, ValueError):
        # The chat is held by a deactivated account, which get_by_chat_id does
        # not see, or by another active account. The admin must delete it or
        # unlink it first.
        return LinkOutcome.TAKEN, None
    return LinkOutcome.LINKED, users.get(target.id)


SEED_STATE_KEY = "telegram:owner_seeded"


def seed_owner_chat_id(db, users, chat_id: str | None) -> bool:
    """Links account no. 1 to the historical TELEGRAM_CHAT_ID, once.

    Not a numbered migration: a migration only receives an SQLite connection
    and runs once and for all, while the chat_id lives in the environment.
    Missing on the day of the migration, it would never be taken up. Here, the
    bootstrap tries again on every start as long as it has not succeeded, then
    stays quiet: a flag in `state` records that it happened.

    Returns True only when it wrote.
    """
    chat_id = (chat_id or "").strip()
    if not chat_id or db.get_state(SEED_STATE_KEY) == "1":
        return False
    owner = users.get(OWNER_USER_ID)
    if owner is None:
        return False
    if owner.telegram_chat_id:
        db.set_state(SEED_STATE_KEY, "1")
        return False

    holder = users.get_by_chat_id(chat_id)
    if holder is not None:
        logger.warning(
            "TELEGRAM_CHAT_ID already linked to account %s: bootstrap of "
            "account no. 1 abandoned", holder.id)
        db.set_state(SEED_STATE_KEY, "1")
        return False
    try:
        users.set_chat_id(owner.id, chat_id)
    except (sqlite3.IntegrityError, ValueError):
        logger.warning(
            "TELEGRAM_CHAT_ID held by a deactivated account: bootstrap of "
            "account no. 1 postponed to the next start")
        return False
    db.set_state(SEED_STATE_KEY, "1")
    return True
