"""In-memory failure budget for the public join endpoint (per process).

Design: the join key is validated FIRST (one indexed `UPDATE`), and a request that presents a
valid key is never refused by this module. Only FAILED attempts are counted, per client address
and per existing call; when a bucket is over its (generous) budget, a failed attempt is answered
`429` instead of `410`. A flood of junk requests from a shared address (a reverse proxy) can
therefore never lock legitimate visitors out, and since the failure answer carries no
information about the key either way, nothing leaks.

Multi-worker caveat: every worker keeps its own counters (N workers = N times the budget). Heavy
flood protection belongs to the reverse proxy (Traefik rate-limit middleware, T-037 and T-071).

Memory: at most `max_keys` buckets. Expired buckets are dropped first; only then the bucket that
was touched longest ago. Single event loop and no `await` inside the methods: no lock needed.
"""

from __future__ import annotations

import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable


class FailureBudget:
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

    def __len__(self) -> int:
        return len(self._hits)

    def record(self, key: str) -> int | None:
        """Count one failure. Returns None while within the budget, else the seconds to wait."""
        now = self._clock()
        hits = self._hits.get(key)
        if hits is None:
            self._make_room(now)
            hits = deque()
            self._hits[key] = hits
        else:
            self._hits.move_to_end(key)
        cutoff = now - self.window_s
        while hits and hits[0] <= cutoff:
            hits.popleft()
        hits.append(now)
        if len(hits) > self.limit:
            return max(1, math.ceil(hits[0] + self.window_s - now))
        return None

    def _make_room(self, now: float) -> None:
        if len(self._hits) < self._max_keys:
            return
        cutoff = now - self.window_s
        for key in [k for k, h in self._hits.items() if not h or h[-1] <= cutoff]:
            del self._hits[key]
        while len(self._hits) >= self._max_keys:
            self._hits.popitem(last=False)


class JoinFailureLimits:
    """Failure budgets per client address and per (existing) call."""

    def __init__(
        self,
        *,
        per_ip: int = 120,
        per_call: int = 30,
        window_s: float = 60.0,
        max_keys: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ip = FailureBudget(per_ip, window_s, clock=clock, max_keys=max_keys)
        self.call = FailureBudget(per_call, window_s, clock=clock, max_keys=max_keys)

    def record_failure(self, ip: str, call_id: str | None) -> int | None:
        """Count a failed attempt; `call_id` only for a call that exists (bounds the keys).
        Returns the `Retry-After` seconds when either budget is exhausted, else None."""
        waits = [self.ip.record(ip[:64])]
        if call_id is not None:
            waits.append(self.call.record(call_id[:64]))
        over = [w for w in waits if w is not None]
        return max(over) if over else None
