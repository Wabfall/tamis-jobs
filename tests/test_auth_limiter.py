"""The sign-in limiter: a guesser locks themself out, not the account."""
from src.auth.limiter import LoginLimiter


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def _fail(limiter, ip, email, times):
    for _ in range(times):
        limiter.failure(ip, email)


def test_five_failures_block_the_ip():
    limiter = LoginLimiter(clock=Clock())
    _fail(limiter, "1.1.1.1", "owner@x.fr", 5)

    assert limiter.blocked("1.1.1.1", "owner@x.fr")
    assert limiter.blocked("1.1.1.1", "someone@x.fr")


def test_five_failures_from_elsewhere_do_not_lock_the_owner_out():
    """Audit: five wrong passwords typed by anyone blocked the owner for
    fifteen minutes."""
    limiter = LoginLimiter(clock=Clock())
    _fail(limiter, "6.6.6.6", "owner@x.fr", 5)

    assert not limiter.blocked("2.2.2.2", "owner@x.fr")


def test_guessing_spread_over_many_ips_still_stops_on_the_email():
    limiter = LoginLimiter(clock=Clock())
    for n in range(50):
        limiter.failure(f"10.0.0.{n}", "owner@x.fr")

    assert limiter.blocked("2.2.2.2", "owner@x.fr")
    assert not limiter.blocked("2.2.2.2", "other@x.fr")


def test_the_block_lifts_after_the_window():
    clock = Clock()
    limiter = LoginLimiter(clock=clock)
    _fail(limiter, "1.1.1.1", "owner@x.fr", 5)

    clock.now += 15 * 60 + 1

    assert not limiter.blocked("1.1.1.1", "owner@x.fr")
