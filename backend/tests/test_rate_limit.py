"""Sliding-window login rate limiter tests."""

from __future__ import annotations

from hub_web.auth import LoginRateLimiter


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _limiter(clock: FakeClock) -> LoginRateLimiter:
    return LoginRateLimiter(max_attempts=5, window_seconds=900, clock=clock)


def test_five_attempts_then_blocked() -> None:
    clock = FakeClock()
    limiter = _limiter(clock)
    key = limiter.key("203.0.113.7", "Admin@Example.com")

    for _ in range(5):
        assert limiter.allow(key) is True
        limiter.record_failure(key)

    assert limiter.allow(key) is False


def test_window_expiry_allows_again_and_purges() -> None:
    clock = FakeClock()
    limiter = _limiter(clock)
    key = "203.0.113.7|user@example.com"

    for _ in range(5):
        limiter.record_failure(key)
    assert limiter.allow(key) is False

    clock.now = 901.0
    assert limiter.allow(key) is True
    assert limiter._failures == {}


def test_distinct_keys_are_independent() -> None:
    clock = FakeClock()
    limiter = _limiter(clock)

    for _ in range(5):
        limiter.record_failure("1.1.1.1|a@example.com")

    assert limiter.allow("1.1.1.1|a@example.com") is False
    assert limiter.allow("1.1.1.1|b@example.com") is True
    assert limiter.allow("2.2.2.2|a@example.com") is True


def test_reset_clears_failures() -> None:
    clock = FakeClock()
    limiter = _limiter(clock)
    key = "1.1.1.1|a@example.com"

    for _ in range(5):
        limiter.record_failure(key)
    assert limiter.allow(key) is False

    limiter.reset(key)
    assert limiter.allow(key) is True


def test_stale_keys_are_pruned() -> None:
    clock = FakeClock()
    limiter = _limiter(clock)

    for index in range(50):
        limiter.record_failure(f"10.0.0.{index}|user@example.com")
    assert len(limiter._failures) == 50

    clock.now = 901.0
    assert limiter.allow("fresh|key") is True
    assert limiter._failures == {}

    limiter.record_failure("fresh|key")
    assert len(limiter._failures) == 1


def test_key_normalises_email_case() -> None:
    assert LoginRateLimiter.key("127.0.0.1", "User@Example.COM") == ("127.0.0.1|user@example.com")
