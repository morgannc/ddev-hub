"""Sliding-window login rate limiter tests.

The limiter is shared by sync login requests running in Starlette's threadpool,
so every mutation goes through :meth:`LoginRateLimiter.try_acquire` under a
lock. The concurrency tests below are the authoritative proof that parallel
requests cannot all pass the check before the failures are counted.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from hub_web.auth import LoginRateLimiter


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _limiter(clock: FakeClock) -> LoginRateLimiter:
    return LoginRateLimiter(max_attempts=5, window_seconds=900, clock=clock)


def test_exactly_max_attempts_then_blocked() -> None:
    clock = FakeClock()
    limiter = _limiter(clock)
    key = limiter.key("203.0.113.7", "Admin@Example.com")

    for _ in range(5):
        assert limiter.try_acquire(key) is True

    assert limiter.try_acquire(key) is False


def test_concurrent_try_acquire_admits_only_max_attempts() -> None:
    clock = FakeClock()
    limiter = _limiter(clock)
    key = "203.0.113.7|user@example.com"
    barrier = threading.Barrier(20)

    def attempt(_index: int) -> bool:
        barrier.wait()
        return limiter.try_acquire(key)

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(attempt, range(20)))

    assert results.count(True) == limiter.max_attempts
    assert results.count(False) == 20 - limiter.max_attempts


def test_window_expiry_allows_again_and_purges() -> None:
    clock = FakeClock()
    limiter = _limiter(clock)
    key = "203.0.113.7|user@example.com"

    for _ in range(5):
        limiter.try_acquire(key)
    assert limiter.try_acquire(key) is False

    clock.now = 901.0
    assert limiter.try_acquire(key) is True
    assert set(limiter._failures) == {key}


def test_distinct_keys_are_independent() -> None:
    clock = FakeClock()
    limiter = _limiter(clock)

    for _ in range(5):
        limiter.try_acquire("1.1.1.1|a@example.com")

    assert limiter.try_acquire("1.1.1.1|a@example.com") is False
    assert limiter.try_acquire("1.1.1.1|b@example.com") is True
    assert limiter.try_acquire("2.2.2.2|a@example.com") is True


def test_reset_clears_attempts() -> None:
    clock = FakeClock()
    limiter = _limiter(clock)
    key = "1.1.1.1|a@example.com"

    for _ in range(5):
        limiter.try_acquire(key)
    assert limiter.try_acquire(key) is False

    limiter.reset(key)
    assert key not in limiter._failures
    assert limiter.try_acquire(key) is True


def test_stale_keys_are_pruned() -> None:
    clock = FakeClock()
    limiter = _limiter(clock)

    for index in range(50):
        limiter.try_acquire(f"10.0.0.{index}|user@example.com")
    assert len(limiter._failures) == 50

    clock.now = 901.0
    assert limiter.try_acquire("fresh|key") is True
    assert set(limiter._failures) == {"fresh|key"}


def test_key_normalises_email_case() -> None:
    assert LoginRateLimiter.key("127.0.0.1", "User@Example.COM") == ("127.0.0.1|user@example.com")
