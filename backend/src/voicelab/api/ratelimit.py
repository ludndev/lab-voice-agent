"""In-memory sliding-window rate limiter (per process).

Multi-worker caveat: every worker keeps its own counters, so N workers allow up to N times the
limit. The join key itself (256 bits, single use, 5 minutes) is what protects a call; this limit
only slows down blind guessing and floods. Single event loop and no `await` inside `hit`: the
check-and-count is atomic without a lock.
"""

from __future__ import annotations

import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable


class SlidingWindowLimiter:
    def __init__(
        self,
        limit: int,
        window_s: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = 10_000,
    ) -> None:
        self.limit = limit
        self.window_s = window_s
        self._clock = clock
        self._max_keys = max_keys
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()

    def hit(self, key: str) -> int | None:
        """Count one attempt. Returns None when allowed, else the seconds to wait (>= 1)."""
        now = self._clock()
        cutoff = now - self.window_s
        hits = self._hits.get(key)
        if hits is None:
            hits = deque()
            self._hits[key] = hits
            while len(self._hits) > self._max_keys:
                self._hits.popitem(last=False)  # oldest key: bounded memory under key floods
        else:
            self._hits.move_to_end(key)
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if len(hits) >= self.limit:
            return max(1, math.ceil(hits[0] + self.window_s - now))
        hits.append(now)
        return None


class JoinRateLimits:
    """Per client address and per call (both counted on every attempt, valid key or not)."""

    def __init__(
        self,
        *,
        per_ip: int = 60,
        per_call: int = 30,
        window_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ip = SlidingWindowLimiter(per_ip, window_s, clock=clock)
        self.call = SlidingWindowLimiter(per_call, window_s, clock=clock)

    def check(self, ip: str, call_id: str) -> int | None:
        return self.ip.hit(ip[:64]) or self.call.hit(call_id[:64])
