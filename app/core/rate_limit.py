"""A small in-memory sliding-window rate limiter.

State lives in the process: with several workers or replicas each one counts on its own, so the
effective limit is multiplied by their number. Move the counters to a store shared by all
processes if that matters.
"""

import math
import time
from collections import deque
from collections.abc import Callable


class RateLimiter:
    def __init__(self, limit: int, window_s: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.window_s = window_s
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}

    def hit(self, key: str) -> int | None:
        """Record a request for `key`. Returns None if it is allowed, otherwise the whole
        seconds to wait before the next one would be (a rejected request is not counted)."""
        now = self._clock()
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - self.window_s:
            hits.popleft()
        if len(hits) >= self.limit:
            return max(1, math.ceil(hits[0] + self.window_s - now))
        hits.append(now)
        return None

    def reset(self) -> None:
        self._hits.clear()
