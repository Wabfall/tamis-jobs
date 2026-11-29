"""Password hashing: argon2id, argon2-cffi's default parameters.

The default parameters follow RFC 9106 (low-memory profile) and evolve with
the library; an old hash stays verifiable because it carries its own
parameters.

`python -m src.auth.passwords` makes the hash of account no. 1, to paste
into the GitHub secret `OWNER_PASSWORD_HASH`. The clear password never leaves
the machine.
"""
import getpass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

# Twelve characters: a short sentence is enough, and it is the only rampart
# of an account exposed on the internet without a second factor.
MIN_PASSWORD_LENGTH = 12

_HASHER = PasswordHasher()  # argon2id by default


def hash_password(pw: str) -> str:
    if not pw:
        raise ValueError("empty password")
    return _HASHER.hash(pw)


def verify_password(hash: str, pw: str) -> bool:
    """True if `pw` matches. An unreadable hash is a refusal, not an error:
    it is the normal state of account no. 1 as long as the environment has
    not configured it."""
    # A hash read from the database or a missing form field may arrive as a
    # non-str (None, an integer...); the primitive refuses instead of
    # crashing. AttributeError is not a TypeError: without this explicit
    # guard, it would not be caught by the exception tuple below.
    if not isinstance(hash, str) or not isinstance(pw, str):
        return False
    try:
        return _HASHER.verify(hash, pw)
    except (VerificationError, InvalidHashError, ValueError):
        return False


def is_argon2_hash(value: str) -> bool:
    return value.startswith("$argon2id$")


def main() -> None:
    first = getpass.getpass("Password: ")
    if len(first) < MIN_PASSWORD_LENGTH:
        raise SystemExit(f"too short: at least {MIN_PASSWORD_LENGTH} characters")
    if first != getpass.getpass("Once more: "):
        raise SystemExit("the two entries differ")
    print(hash_password(first))


if __name__ == "__main__":
    main()
