"""Accounts and doubles shared by the Telegram tests (batch 5).

Outside conftest.py, which other batches modify in parallel.
"""
from types import SimpleNamespace

from src.auth.tokens import hash_token
from src.users import OWNER_USER_ID, UserRepository

PASSWORD = "cheval-agrafe-batterie-correcte"


def owner(users: UserRepository, chat_id: str | None = "42"):
    """Account #1, admin, linked to `chat_id`.

    Created if missing: depending on batch 1, a fresh database already contains
    it or not. AUTOINCREMENT on an empty table gives it id 1.
    """
    user = users.get(OWNER_USER_ID)
    if user is None:
        user = users.create("owner@example.com", "Camille", PASSWORD,
                            is_admin=True)
    assert user.id == OWNER_USER_ID
    users.set_admin(user.id, True)
    users.set_chat_id(user.id, chat_id)
    return users.get(user.id)


def member(users: UserRepository, email: str, chat_id: str | None = None,
           *, admin: bool = False):
    user = users.create(email, email.split("@")[0], PASSWORD, is_admin=admin)
    if chat_id is not None:
        users.set_chat_id(user.id, chat_id)
    return users.get(user.id)


def prefs(alert: int = 80, digest: int = 55, size: int = 5,
          profile: str = ""):
    """What batch 5 reads from a ScoringPrefs, and nothing else."""
    return SimpleNamespace(alert_threshold=alert, digest_threshold=digest,
                           digest_size=size, profile_text=profile)


def expire_token(db, token: str) -> None:
    """Expires a token without waiting fifteen minutes.

    Any ISO date from the year 2000 precedes an `expires_at` written by
    OneTimeTokens, whatever its exact format.
    """
    with db._conn() as conn:
        conn.execute(
            "UPDATE one_time_tokens SET expires_at = ? WHERE token_hash = ?",
            ("2000-01-01T00:00:00+00:00", hash_token(token)),
        )


def score_row(row: dict) -> dict:
    """Completes a test dict to the shape the contract amendment sets for
    UserScores (point 11): score, prescore, decoded axes, refined."""
    return {"prescore": row["score"], "axes": {}, "refined": False, **row}


class FakeScores:
    """UserScores on the surface, with the semantics batch 5 expects of it.

    Tests only give `score` (and sometimes `axes`): each returned row is
    completed by `score_row`, as the real UserScores would return it.
    """

    def __init__(self, pending=None, top=None):
        self.pending = pending or {}      # user_id -> [(Job, dict)]
        self.top_rows = top or {}         # user_id -> [(Job, dict)]
        self.thresholds: list[tuple[int, int]] = []
        self.notified: dict[int, set[str]] = {}

    def pending_alerts(self, user_id, threshold):
        self.thresholds.append((user_id, threshold))
        already = self.notified.get(user_id, set())
        return [(job, score_row(row)) for job, row in self.pending.get(user_id, [])
                if row["score"] >= threshold and job.id not in already]

    def top(self, user_id, *, limit, min_score=None):
        return [(job, score_row(row))
                for job, row in self.top_rows.get(user_id, [])[:limit]]

    def mark_notified(self, user_id, job_ids):
        self.notified.setdefault(user_id, set()).update(job_ids)


class RecordingNotifier:
    """TelegramNotifier on the surface: each send recorded with its chat.

    `fail` maps a chat to the exception a send to it raises — a Forbidden for a
    user who blocked the bot.
    """

    def __init__(self, fail=None):
        self.sent: list[tuple[str, str, object]] = []
        self._fail = fail or {}

    async def _record(self, chat_id, kind, payload):
        if chat_id in self._fail:
            raise self._fail[chat_id]
        self.sent.append((chat_id, kind, payload))

    def chats(self, kind: str) -> list[str]:
        return [chat for chat, k, _ in self.sent if k == kind]

    async def send_alert(self, chat_id, job, language=None):
        await self._record(chat_id, "alert", job)

    async def send_digest(self, chat_id, jobs, limit=5, language=None):
        shown = list(jobs)[:limit]
        await self._record(chat_id, "digest", shown)
        return shown

    async def send_mail_recap(self, chat_id, rows, language=None):
        await self._record(chat_id, "recap", rows)
        return bool(rows)

    async def send_mail_proposal(self, chat_id, entry, language=None):
        await self._record(chat_id, "proposal", entry)

    async def send_mail_applied(self, chat_id, entry, language=None):
        await self._record(chat_id, "applied", entry)

    async def send_source_event(self, chat_id, event, name, error="",
                                alternatives=None, language=None):
        await self._record(chat_id, "source", (event, name))

    async def send_health(self, chat_id, stats, language=None):
        await self._record(chat_id, "health", stats)

    async def send_error(self, chat_id, text, language=None):
        await self._record(chat_id, "error", text)

    async def send_text(self, chat_id, text, reply_markup=None):
        await self._record(chat_id, "text", text)

    async def send_document(self, chat_id, content, filename, caption):
        await self._record(chat_id, "document", filename)

    def format_job(self, job, header, language=None):
        return f"{header} — {job.title}"
