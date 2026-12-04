"""The application file: read back and edited, from Telegram or the web.

Generating it with the model is a Pro feature (`tamis_jobs_pro`), reached
through `pack()`: absent, the core still tracks applications and keeps a file
written by hand. The refusal vocabulary lives here so that Telegram and the
board word a refusal the same way whichever package raised it.

The `.md` file stays the source of the text: `applications.letter_path` points
at it, and an edit made on the board rewrites it in place.
"""
import logging
import re
from pathlib import Path

from src import budget, extensions
from src.models import Job

logger = logging.getLogger(__name__)

_SAFE_NAME = re.compile(r"[^a-z0-9]+")

# Past this, it is no longer a file but a dump: the generated one is a few
# kilobytes, and the page caps the field too.
MAX_DOSSIER_CHARS = 60_000

# Why a file was not generated. Codes, not sentences: Telegram and the web
# word them in their own way.
NO_PROFILE = "profile"
BUDGET = budget.BUDGET
RATE = budget.RATE


# The service an extension provides to generate files (`generate`, `check`).
PACK_SERVICE = "application_pack"


class DossierRefused(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def pack():
    """The generator of application files, or None on a bare core."""
    return extensions.current().service(PACK_SERVICE)


def dossier_path(letters_dir, user_id: int, job: Job) -> Path:
    """One folder per account: two users preparing the same offer would
    otherwise write the same file."""
    slug = _SAFE_NAME.sub("-", f"{job.company} {job.title}".lower()).strip("-")
    return Path(letters_dir) / str(user_id) / f"{slug[:60]}-{job.id}.md"


def _owned(letters_dir, user_id: int, stored: str | None) -> Path | None:
    """The stored path, if it lies in this account's folder.

    `letter_path` comes from the database, but it is a path read and written
    on a web request: a row pointing elsewhere (an old layout, a hand edit)
    is treated as no file rather than followed.
    """
    if not stored:
        return None
    folder = (Path(letters_dir) / str(user_id)).resolve()
    path = Path(stored).resolve()
    if folder not in path.parents:
        return None
    return path


def read(db, user_id: int, job_id: str, *, letters_dir) -> str | None:
    """The file's text, or None if there is none (or it went missing)."""
    application = db.get_application(job_id, user_id=user_id)
    path = _owned(letters_dir, user_id,
                  application and application["letter_path"])
    if path is None or not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def save(db, user_id: int, job: Job, text: str, *, letters_dir) -> Path:
    """Rewrites the file with the edited text; creates it if needed.

    Written by hand, it costs nothing: no budget check. An application row is
    created at "prepared" when there was none, as a generated file would.
    """
    if len(text) > MAX_DOSSIER_CHARS:
        raise ValueError(f"file longer than {MAX_DOSSIER_CHARS} characters")
    application = db.get_application(job.id, user_id=user_id)
    path = _owned(letters_dir, user_id,
                  application and application["letter_path"])
    if path is None:
        path = dossier_path(letters_dir, user_id, job)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    db.record_application(job.id, str(path), user_id=user_id, source="web")
    return path


# The file as it was sent: kept beside the working copy, one per sending
# day, so a recruiter calling back weeks later can be answered with the
# version they read, whatever was edited since.
def _sent_name(path: Path, day: str) -> Path:
    return path.with_name(f"{path.stem}-sent-{day}.md")


def snapshot_sent(db, user_id: int, job_id: str, *, letters_dir, day: str) -> Path | None:
    """Copies the application file as sent on `day` (YYYY-MM-DD); None when
    there is no file. Sending twice the same day keeps the first copy."""
    application = db.get_application(job_id, user_id=user_id)
    path = _owned(letters_dir, user_id, application and application["letter_path"])
    if path is None or not path.is_file():
        return None
    copy = _sent_name(path, day)
    if not copy.exists():
        copy.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    return copy


def sent_copies(db, user_id: int, job_id: str, *, letters_dir) -> list[dict]:
    """The copies kept when the application was sent, oldest first:
    `[{"day": "2026-11-26", "chars": 2310}]`."""
    application = db.get_application(job_id, user_id=user_id)
    path = _owned(letters_dir, user_id, application and application["letter_path"])
    if path is None:
        return []
    found = []
    for copy in sorted(path.parent.glob(f"{path.stem}-sent-*.md")):
        day = copy.stem.rsplit("-sent-", 1)[-1]
        found.append({"day": day, "chars": len(copy.read_text(encoding="utf-8"))})
    return found


def read_sent(db, user_id: int, job_id: str, day: str, *, letters_dir) -> str | None:
    """The copy sent on `day`, or None."""
    application = db.get_application(job_id, user_id=user_id)
    path = _owned(letters_dir, user_id, application and application["letter_path"])
    if path is None or not _DAY.fullmatch(day or ""):
        return None
    copy = _sent_name(path, day)
    return copy.read_text(encoding="utf-8") if copy.is_file() else None
