from app.api.v1.incidents import ingest_limiter
from app.core.config import settings
from app.core.rate_limit import RateLimiter


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_allows_up_to_the_limit_then_reports_the_wait():
    clock = Clock()
    limiter = RateLimiter(3, window_s=60, clock=clock)
    assert [limiter.hit("device:dk_a") for _ in range(3)] == [None, None, None]
    clock.now += 20
    assert limiter.hit("device:dk_a") == 40  # the oldest hit leaves the window in 40 s


def test_window_slides_and_rejected_requests_are_not_counted():
    clock = Clock()
    limiter = RateLimiter(2, window_s=60, clock=clock)
    limiter.hit("op-1")
    clock.now += 30
    limiter.hit("op-1")
    for _ in range(5):
        assert limiter.hit("op-1") is not None
    clock.now += 30  # the first hit has left the window, the retries never entered it
    assert limiter.hit("op-1") is None
    assert limiter.hit("op-1") == 30


def test_keys_are_counted_separately_and_reset_clears_them():
    limiter = RateLimiter(1, window_s=60, clock=Clock())
    assert limiter.hit("device:dk_a") is None
    assert limiter.hit("device:dk_b") is None
    assert limiter.hit("op-1") is None
    assert limiter.hit("device:dk_a") is not None
    limiter.reset()
    assert limiter.hit("device:dk_a") is None


def test_ingest_allows_60_requests_per_minute_by_default():
    assert settings.INGEST_RATE_LIMIT_PER_MINUTE == 60
    assert (ingest_limiter.limit, ingest_limiter.window_s) == (60, 60)
