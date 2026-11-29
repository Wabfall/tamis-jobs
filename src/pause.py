"""The pause: no more notifications, no more email reading, per user.

A module of its own, and not two lines in the bot: the collection cycle, the
digest, email reading and the Telegram commands all read this state, and
batches 5 and 6 add their own callers. A single key, a single way to read it.
"""
from src.users import user_state_key

PAUSE_KEY = "notifications_paused"


def is_paused(db, user_id: int) -> bool:
    return db.get_state(user_state_key(user_id, PAUSE_KEY), "0") == "1"


def set_paused(db, user_id: int, paused: bool) -> None:
    db.set_state(user_state_key(user_id, PAUSE_KEY), "1" if paused else "0")
