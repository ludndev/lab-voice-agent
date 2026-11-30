"""In-memory failure budget for the public join endpoint (per process).

Design: the join key is validated FIRST (one indexed `UPDATE`), and a request that presents a
valid key is never refused by this module. Only FAILED attempts are counted, per client address
and per REQUESTED call id (existing or not, so a 429 never reveals that a call exists). When a
bucket is over its (generous) budget, a failed attempt is answered `429` instead of `410`. A
flood of junk requests from a shared address (a reverse proxy) can therefore never lock
legitimate visitors out, and the failure answer carries no information about the key.

Multi-worker caveat: every worker keeps its own counters (N workers = N times the budget). Heavy
flood protection belongs to the reverse proxy (Traefik rate-limit middleware, T-037 and T-071).

Memory: at most `max_keys` buckets, fixed-size keys and at most `limit + 1` timestamps per
bucket. Eviction works from the old end of the table (expired buckets, else the least recently
touched). Single event loop and no `await` inside the methods: no lock needed.
"""

from __future__ import annotations

import hashlib
import ipaddress
import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable


def client_key(host: str | None) -> str:
    """Bounded key of a client address: IPv6 clients are grouped by /64 (one subscriber owns a
    whole /64, so rotating inside it must not reset the budget); anything else is truncated."""
    if not host:
        return "unknown"
    try:
        address = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return host[:64]
    if isinstance(address, ipaddress.IPv6Address):
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address)


def id_key(requested: str) -> str:
    """Fixed-length key of the REQUESTED call id, whether or not that call exists: arbitrary
    strings (any length or characters) can neither create oversized keys nor be told apart."""
    digest = hashlib.sha256(requested.encode("utf-8", "replace")[:512]).hexdigest()
    return digest[:32]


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
        """Count one failure. Returns None while within the budget, else the seconds to wait.

        O(1) amortised: each bucket keeps at most `limit + 1` timestamps, and making room only
        looks at the old end of the table."""
        now = self._clock()
        hits = self._hits.get(key)
        if hits is None:
            self._make_room(now)
            hits = deque(maxlen=self.limit + 1)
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
        """Evict from the least recently touched end: expired buckets while there are any,
        and at least one bucket when the table is full."""
        cutoff = now - self.window_s
        full = len(self._hits) >= self._max_keys
        while self._hits:
            oldest = next(iter(self._hits))
            hits = self._hits[oldest]
            expired = not hits or hits[-1] <= cutoff
            if not expired and not full:
                return
            del self._hits[oldest]
            full = False


class JoinFailureLimits:
    """Failure budgets per client address and per requested call id (existing or not)."""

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

    def record_failure(self, host: str | None, requested_id: str) -> int | None:
        """Count a failed attempt. The same two budgets apply to every requested id, so an
        existing call and an unknown one behave identically. Returns the `Retry-After`
        seconds when either budget is exhausted, else None."""
        waits = [self.ip.record(client_key(host)), self.call.record(id_key(requested_id))]
        over = [w for w in waits if w is not None]
        return max(over) if over else None
