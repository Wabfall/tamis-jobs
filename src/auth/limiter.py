"""Rate limiting of sign-in attempts, in memory."""
import time
from collections import deque
from datetime import timedelta
from typing import Callable


_PRUNE_ABOVE = 10_000


class LoginLimiter:
    """Refuses five failures in fifteen minutes from one IP, and fifty on one
    email from anywhere.

    Five per email let anyone lock the owner out for fifteen minutes with five
    wrong passwords (audit, verified end to end). Counted per IP, a guesser
    only locks themself out. The email count stays, ten times looser, against
    guessing spread over many addresses: with argon2 and 12 characters at
    least, fifty tries a quarter of an hour are harmless.
    """

    def __init__(self, max_failures: int = 5,
                 window: timedelta = timedelta(minutes=15),
                 clock: Callable[[], float] = time.monotonic,
                 max_per_email: int = 50):
        self._max = max_failures
        self._max_email = max_per_email
        self._window = window.total_seconds()
        self._clock = clock
        self._failures: dict[str, deque[float]] = {}

    def _recent(self, key: str) -> int:
        stamps = self._failures.get(key)
        if not stamps:
            return 0
        cutoff = self._clock() - self._window
        while stamps and stamps[0] <= cutoff:
            stamps.popleft()
        if not stamps:
            del self._failures[key]
            return 0
        return len(stamps)

    def blocked(self, ip: str, email: str) -> bool:
        return (self._recent(f"ip:{ip}") >= self._max
                or (bool(email)
                    and self._recent(f"email:{email}") >= self._max_email))

    def failure(self, ip: str, email: str) -> None:
        now = self._clock()
        keys = [f"ip:{ip}"] + ([f"email:{email}"] if email else [])
        for key in keys:
            self._failures.setdefault(key, deque()).append(now)
        if len(self._failures) > _PRUNE_ABOVE:
            for key in list(self._failures):
                self._recent(key)

    def success(self, email: str) -> None:
        self._failures.pop(f"email:{email}", None)
