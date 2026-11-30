"""When the agent leaves the call. Pure and unit-testable: no LiveKit import, injectable clock.

Rules (build brief section 6, ticket T-033):

- no human joined within `no_join_timeout_s` (60 s) of the job start: leave;
- the human left and did not come back within `leave_grace_s` (10 s): leave;
- `max_duration_s` after the human joined: speak a warning `warning_lead_s` before, then leave;
- `end_call` (or any other caller) asks to end: leave now;
- hard stop: whatever happens, the job ends `hard_stop_margin_s` after the latest possible end.

Every timer is a cancellable task driven by `Clock.sleep`. The end is reached at most once: the
reason is set synchronously (so a race between two timers has a single winner), and the end
callback runs in its own task that timer cancellation cannot interrupt. The callbacks are
bounded by `end_timeout_s`, so a hung callback cannot hang the worker.
"""

from __future__ import annotations

import asyncio
import enum
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

import structlog

log = structlog.get_logger("voicelab.agent.lifecycle")

NO_JOIN_TIMEOUT_S = 60.0
LEAVE_GRACE_S = 10.0
WARNING_LEAD_S = 60
HARD_STOP_MARGIN_S = 30.0
END_TIMEOUT_S = 20.0


class Clock(Protocol):
    def now(self) -> float: ...

    async def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def now(self) -> float:
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class EndReason(enum.StrEnum):
    NO_HUMAN_JOINED = "no_human_joined"
    HUMAN_LEFT = "human_left"
    MAX_DURATION = "max_duration"
    END_CALL = "end_call"  # the `end_call` tool
    SESSION_CLOSED = "session_closed"  # the AgentSession closed by itself (error, disconnect)
    HARD_STOP = "hard_stop"


def warning_lead_s(max_duration_s: int) -> int:
    """Seconds before the end at which the warning is spoken: 60, or a quarter of a short
    duration (at least 5), so that a 30 s call is warned at 23 s."""
    return min(WARNING_LEAD_S, max(5, max_duration_s // 4))


@dataclass(frozen=True)
class LifecycleConfig:
    max_duration_s: int
    no_join_timeout_s: float = NO_JOIN_TIMEOUT_S
    leave_grace_s: float = LEAVE_GRACE_S
    hard_stop_margin_s: float = HARD_STOP_MARGIN_S
    end_timeout_s: float = END_TIMEOUT_S

    @property
    def warning_lead_s(self) -> int:
        return warning_lead_s(self.max_duration_s)

    @property
    def hard_stop_after_s(self) -> float:
        """From the start: the longest legitimate call (wait for the human, then max duration)
        plus a margin."""
        return self.no_join_timeout_s + self.max_duration_s + self.hard_stop_margin_s


class SessionLifecycle:
    """Timers of one call. Create it, `start()` it, feed it `human_joined` / `human_left`."""

    def __init__(
        self,
        config: LifecycleConfig,
        *,
        on_warning: Callable[[int], Awaitable[None]],
        on_end: Callable[[EndReason], Awaitable[None]],
        clock: Clock | None = None,
    ) -> None:
        self._config = config
        self._on_warning = on_warning
        self._on_end = on_end
        self._clock: Clock = clock or SystemClock()
        self._no_join: asyncio.Task[None] | None = None
        self._leave: asyncio.Task[None] | None = None
        self._warning: asyncio.Task[None] | None = None
        self._max: asyncio.Task[None] | None = None
        self._hard_stop: asyncio.Task[None] | None = None
        self._end_task: asyncio.Task[None] | None = None
        self._reason: EndReason | None = None
        self._started = False
        self._human_present = False
        self._ever_joined = False
        self._ended = asyncio.Event()
        self._background: set[asyncio.Task[None]] = set()

    # --- state -------------------------------------------------------------------------

    @property
    def end_reason(self) -> EndReason | None:
        return self._reason

    @property
    def is_ending(self) -> bool:
        return self._reason is not None

    @property
    def human_present(self) -> bool:
        return self._human_present

    async def wait_ended(self) -> None:
        """Returns once the end callback has finished (or timed out)."""
        await self._ended.wait()

    # --- inputs ------------------------------------------------------------------------

    def start(self) -> None:
        """Arm the no-join timer and the hard stop. Call once, at the job start."""
        if self._started or self.is_ending:
            return
        self._started = True
        self._no_join = self._spawn(self._config.no_join_timeout_s, self._no_join_fired)
        self._hard_stop = self._spawn(self._config.hard_stop_after_s, self._hard_stop_fired)

    def human_joined(self) -> None:
        """The human is in the room (first join or reconnection)."""
        if self.is_ending:
            return
        self._human_present = True
        self._cancel("_no_join")
        self._cancel("_leave")
        if not self._ever_joined:
            self._ever_joined = True
            lead = self._config.warning_lead_s
            max_s = self._config.max_duration_s
            self._warning = self._spawn(max_s - lead, self._warning_fired)
            self._max = self._spawn(max_s, self._max_fired)

    def human_left(self) -> None:
        """The human left the room: leave after the grace period unless they come back."""
        if self.is_ending or not self._human_present:
            return
        self._human_present = False
        self._cancel("_leave")
        self._leave = self._spawn(self._config.leave_grace_s, self._leave_fired)

    def request_end(self, reason: EndReason) -> bool:
        """End now. False when an end is already under way (the first reason wins)."""
        return self._begin_end(reason)

    def stop(self) -> None:
        """Cancel every timer without calling the end callback (the session ended elsewhere)."""
        if self._reason is None:
            self._reason = EndReason.SESSION_CLOSED
            self._ended.set()
        self._cancel_timers()

    # --- timers ------------------------------------------------------------------------

    def _spawn(self, delay: float, fired: Callable[[], Awaitable[None]]) -> asyncio.Task[None]:
        async def run() -> None:
            await self._clock.sleep(max(0.0, delay))
            await fired()

        return asyncio.create_task(run())

    def _cancel(self, name: str) -> None:
        task: asyncio.Task[None] | None = getattr(self, name)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        setattr(self, name, None)

    def _cancel_timers(self) -> None:
        for name in ("_no_join", "_leave", "_warning", "_max", "_hard_stop"):
            self._cancel(name)

    async def _no_join_fired(self) -> None:
        if not self._human_present:
            self._begin_end(EndReason.NO_HUMAN_JOINED)

    async def _leave_fired(self) -> None:
        if not self._human_present:
            self._begin_end(EndReason.HUMAN_LEFT)

    async def _max_fired(self) -> None:
        self._begin_end(EndReason.MAX_DURATION)

    async def _hard_stop_fired(self) -> None:
        self._begin_end(EndReason.HARD_STOP)

    async def _warning_fired(self) -> None:
        if self.is_ending:
            return
        seconds_left = self._config.warning_lead_s
        # The warning may be slow (it is spoken): do not hold the timer task on it.
        task = asyncio.create_task(self._run_warning(seconds_left))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _run_warning(self, seconds_left: int) -> None:
        try:
            await asyncio.wait_for(self._on_warning(seconds_left), self._config.end_timeout_s)
        except Exception as exc:  # incl. TimeoutError: a failed warning never blocks the end
            log.warning("agent.lifecycle.warning_failed", error_type=type(exc).__name__)

    # --- end ---------------------------------------------------------------------------

    def _begin_end(self, reason: EndReason) -> bool:
        if self._reason is not None:
            return False
        self._reason = reason
        self._cancel_timers()
        log.info("agent.lifecycle.ending", reason=reason.value)
        self._end_task = asyncio.create_task(self._run_end(reason))
        return True

    async def _run_end(self, reason: EndReason) -> None:
        try:
            await asyncio.wait_for(self._on_end(reason), self._config.end_timeout_s)
        except Exception as exc:  # incl. TimeoutError
            log.error(
                "agent.lifecycle.end_failed", reason=reason.value, error_type=type(exc).__name__
            )
        finally:
            self._ended.set()
