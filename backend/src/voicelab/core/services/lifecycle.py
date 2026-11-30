"""Call lifecycle side effects: room cleanup, channel call end, 60 s missed timer, startup sweep.

`calls.transition` only changes the database. This module adds what must follow a terminal
transition (delete the LiveKit room, end the call on the chat platform) and the time-based
transitions (`ringing` -> `missed` after 60 s; stale rows after a restart). No FastAPI and no chat
SDK here.

Every side effect is best-effort: a failure is logged (class name only, never a message that
could hold a secret) and recorded as a `CallEvent`, and never raised into the caller. Who wins
a race is decided by the atomic transition of `calls.transition`, never by the timers: a timer
that loses simply does nothing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voicelab.core.channels import ChannelRegistry
from voicelab.core.errors import InvalidTransition
from voicelab.core.models import (
    TERMINAL_STATUSES,
    AgentProfile,
    Call,
    CallEvent,
    CallStatus,
    utcnow,
)
from voicelab.core.services.calls import Clock, RoomManager, transition

log = structlog.get_logger("voicelab.core.lifecycle")

Sleep = Callable[[float], Awaitable[None]]

MISSED_DELAY_S = 60.0
SIDE_EFFECT_TIMEOUT_S = 10.0
# Background side effects (room delete, channel end) run at most this many at a time.
SIDE_EFFECT_CONCURRENCY = 8
# `shutdown()` lets background side effects finish this long before cancelling them.
SHUTDOWN_GRACE_S = 2.0
# `drain()` gives up after this long (tests, orderly shutdown).
DRAIN_TIMEOUT_S = 30.0
# Listing rooms during the sweep must not hold the DB phase hostage.
ROOM_CHECK_TIMEOUT_S = 5.0
SWEEP_BATCH_SIZE = 200
# Active calls get this long past `max_duration_s` before the sweep calls them dead.
MAX_DURATION_GRACE_S = 60.0
# An active call whose room is missing is only failed once it has been active this long
# (room listing right after a join must not race the room creation).
ROOM_GONE_GRACE_S = 30.0
DEFAULT_MAX_DURATION_S = 600
ROOM_PREFIX = "call-"


class RoomChecker(Protocol):
    async def existing_rooms(self, room_names: Sequence[str]) -> set[str] | None:
        """The names that still exist, or None when LiveKit is unreachable."""
        ...

    async def call_rooms(self) -> list[str] | None:
        """Names of every room starting with `call-`, or None when LiveKit is unreachable."""
        ...


class CallLifecycle:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        channels: ChannelRegistry,
        rooms: RoomManager,
        *,
        clock: Clock = utcnow,
        sleep: Sleep = asyncio.sleep,
        missed_delay_s: float = MISSED_DELAY_S,
    ) -> None:
        self._sessions = session_factory
        self._channels = channels
        self._rooms = rooms
        self._clock = clock
        self._sleep = sleep
        self.missed_delay_s = missed_delay_s
        self._timers: dict[str, asyncio.Task[None]] = {}
        self._inflight: set[asyncio.Future[bool]] = set()
        self._background: set[asyncio.Task[None]] = set()
        self._side_effect_slots = asyncio.Semaphore(SIDE_EFFECT_CONCURRENCY)
        self._closed = False

    # ------------------------------------------------------------------ transitions

    async def finish_call(
        self,
        call_id: str,
        to: CallStatus,
        *,
        event_type: str,
        payload: dict[str, Any] | None = None,
        background: bool = False,
        remove_participant: bool = False,
    ) -> bool:
        """Move a live call to the terminal status `to`, then run the side effects.

        `remove_participant=True` (the user left) also calls `Channel.remove_participant`
        before `Channel.end_call`, best effort.

        Returns True when THIS call applied the transition, False when another actor already
        moved the call (the loser does nothing more). Only `CallNotFound` can be raised.

        `background=False` awaits the side effects (room delete, channel end: up to 10 s each).
        Request handlers and sweeps pass `background=True`: the transition is committed when
        this returns and the side effects run as tracked tasks (`drain()` waits for them,
        `shutdown()` bounds them).
        """
        if to not in TERMINAL_STATUSES:
            raise ValueError("finish_call only takes a terminal status")
        try:
            async with self._sessions() as session, session.begin():
                applied = await transition(
                    session,
                    call_id,
                    to,
                    event_type=event_type,
                    payload=payload,
                    now=self._clock(),
                    idempotent=True,
                )
        except InvalidTransition:
            applied = False
        self.cancel_timer(call_id)
        if applied:
            if background:
                self.spawn_side_effects(call_id, remove_participant=remove_participant)
            else:
                await self.run_side_effects(call_id, remove_participant=remove_participant)
        return applied

    async def mark_active(
        self,
        call_id: str,
        *,
        event_type: str = "call.active",
        payload: dict[str, Any] | None = None,
    ) -> bool:
        """The user is in the room: cancel the missed timer, then `ringing -> active`.

        True when THIS caller applied the transition; False for a replay (already active) or
        when the call is already terminal (the join lost against the timer or a hangup).
        Only `CallNotFound` can be raised."""
        self.cancel_timer(call_id)
        try:
            async with self._sessions() as session, session.begin():
                return await transition(
                    session,
                    call_id,
                    CallStatus.ACTIVE,
                    event_type=event_type,
                    payload=payload,
                    now=self._clock(),
                    idempotent=True,
                )
        except InvalidTransition:
            return False

    def spawn_participant_add(self, call_id: str) -> None:
        """Best-effort background `Channel.add_participant` (skipped without a channel call)."""
        if self._closed:
            return
        task = asyncio.create_task(self._bounded_participant_add(call_id), name=f"join-{call_id}")
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _bounded_participant_add(self, call_id: str) -> None:
        async with self._side_effect_slots:
            try:
                async with self._sessions() as session:
                    row = (
                        await session.execute(
                            select(Call.channel, Call.channel_call_id, Call.channel_user_id).where(
                                Call.id == call_id
                            )
                        )
                    ).first()
                if row is None or row.channel_call_id is None:
                    return
                adapter = self._channels.get(row.channel)
                async with asyncio.timeout(SIDE_EFFECT_TIMEOUT_S):
                    await adapter.add_participant(
                        channel_call_id=row.channel_call_id, user_id=row.channel_user_id
                    )
            except Exception as exc:
                log.warning("channel_join_failed", call_id=call_id, error=type(exc).__name__)
                await self._record(
                    call_id, "channel.participant_failed", {"error": type(exc).__name__}
                )

    def spawn_side_effects(self, call_id: str, *, remove_participant: bool = False) -> None:
        """Run `run_side_effects` as a tracked background task, `SIDE_EFFECT_CONCURRENCY` at a
        time. After `shutdown()` nothing is spawned. A room left behind (cancelled, skipped or
        failed delete) is NOT closed by LiveKit while the agent is in it (`empty_timeout` only
        applies to EMPTY rooms): the next startup sweep reconciles it, and the agent leaves a
        room whose human never came (T-033)."""
        if self._closed:
            return
        task = asyncio.create_task(
            self._bounded_side_effects(call_id, remove_participant), name=f"end-{call_id}"
        )
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _bounded_side_effects(self, call_id: str, remove_participant: bool = False) -> None:
        async with self._side_effect_slots:
            await self.run_side_effects(call_id, remove_participant=remove_participant)

    def spawn_room_delete(self, room_name: str) -> None:
        """Best-effort background delete of a room (orphan reconciliation)."""
        if self._closed:
            return
        task = asyncio.create_task(self._bounded_room_delete(room_name), name=f"orphan-{room_name}")
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _bounded_room_delete(self, room_name: str) -> None:
        async with self._side_effect_slots:
            try:
                async with asyncio.timeout(SIDE_EFFECT_TIMEOUT_S):
                    await self._rooms.delete_room(room_name)
                log.info("orphan_room_deleted", room=room_name)
            except Exception as exc:
                log.warning("orphan_room_delete_failed", error=type(exc).__name__)

    async def drain(self, timeout: float = DRAIN_TIMEOUT_S) -> None:  # noqa: ASYNC109
        """Wait for the background side effects started so far (tests, orderly shutdown).

        Only tasks that are NOT done are awaited: a finished task whose done-callback has not
        run yet is still in `_background`, and awaiting it never yields to the event loop (a
        busy loop on Python 3.12). Every pass yields once and the whole wait is bounded."""
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while pending := [t for t in self._background if not t.done()]:
            remaining = end - loop.time()
            if remaining <= 0:
                log.warning("drain_timeout", pending=len(pending))
                return
            await asyncio.wait(pending, timeout=remaining)
            await asyncio.sleep(0)

    async def run_side_effects(self, call_id: str, *, remove_participant: bool = False) -> None:
        """Delete the room and end the channel call of a TERMINAL call. Never raises.

        Skips the channel call when `channel_call_id` is None (fallback button mode). Safe to
        repeat: deleting a missing room is fine; callers run it once, after winning the
        transition."""
        try:
            async with self._sessions() as session:
                row = (
                    await session.execute(
                        select(
                            Call.status,
                            Call.room_name,
                            Call.channel,
                            Call.channel_call_id,
                            Call.channel_user_id,
                            Call.duration_s,
                        ).where(Call.id == call_id)
                    )
                ).first()
        except Exception as exc:
            log.warning("side_effects_read_failed", call_id=call_id, error=type(exc).__name__)
            return
        if row is None or CallStatus(row.status) not in TERMINAL_STATUSES:
            return

        try:
            async with asyncio.timeout(SIDE_EFFECT_TIMEOUT_S):
                await self._rooms.delete_room(row.room_name)
        except Exception as exc:
            log.warning("room_delete_failed", call_id=call_id, error=type(exc).__name__)
            await self._record(call_id, "room.delete_failed", {"error": type(exc).__name__})

        if row.channel_call_id is None:
            return
        if remove_participant:
            try:
                adapter = self._channels.get(row.channel)
                async with asyncio.timeout(SIDE_EFFECT_TIMEOUT_S):
                    await adapter.remove_participant(
                        channel_call_id=row.channel_call_id, user_id=row.channel_user_id
                    )
            except Exception as exc:
                log.warning("channel_leave_failed", call_id=call_id, error=type(exc).__name__)
                await self._record(
                    call_id, "channel.participant_failed", {"error": type(exc).__name__}
                )
        try:
            adapter = self._channels.get(row.channel)
            async with asyncio.timeout(SIDE_EFFECT_TIMEOUT_S):
                await adapter.end_call(
                    channel_call_id=row.channel_call_id, duration_s=row.duration_s or 0
                )
        except Exception as exc:
            log.warning("channel_end_failed", call_id=call_id, error=type(exc).__name__)
            await self._record(call_id, "channel.end_failed", {"error": type(exc).__name__})

    async def _record(self, call_id: str, event_type: str, payload: dict[str, Any]) -> None:
        try:
            async with self._sessions() as session, session.begin():
                session.add(
                    CallEvent(call_id=call_id, type=event_type, payload=payload, at=self._clock())
                )
        except Exception as exc:
            log.warning("event_write_failed", call_id=call_id, error=type(exc).__name__)

    # ------------------------------------------------------------------ missed timer

    def schedule_missed_timer(self, call_id: str, delay: float | None = None) -> None:
        """In 60 s (or `delay`), move the call ringing -> missed unless something else moved it
        first. Replaces any timer of the same call. Ignored after `shutdown()`.

        The timer is in memory: a restart loses it, `sweep_stale_calls` covers that."""
        if self._closed:
            return
        self.cancel_timer(call_id)
        wait = self.missed_delay_s if delay is None else max(0.0, delay)
        task = asyncio.create_task(self._missed_after(call_id, wait), name=f"missed-{call_id}")
        self._timers[call_id] = task
        task.add_done_callback(lambda t, cid=call_id: self._forget(cid, t))

    def _forget(self, call_id: str, task: asyncio.Task[None]) -> None:
        if self._timers.get(call_id) is task:
            del self._timers[call_id]

    def cancel_timer(self, call_id: str) -> bool:
        """Cancel the pending timer of a call (call became active or terminal). A timer that
        already started its transition has left the registry (`_missed_after`): it is not
        cancelled and finishes through the compare-and-set."""
        task = self._timers.pop(call_id, None)
        return task.cancel() if task is not None else False

    def pending_timers(self) -> set[str]:
        return set(self._timers)

    async def _missed_after(self, call_id: str, delay: float) -> None:
        await self._sleep(delay)
        # From here the transition and its side effects run to the end, even on shutdown: leave
        # the registry so nothing cancels this task, and shield the work.
        current = asyncio.current_task()
        if current is not None and self._timers.get(call_id) is current:
            del self._timers[call_id]
        work = asyncio.ensure_future(
            self.finish_call(
                call_id,
                CallStatus.MISSED,
                event_type="call.missed",
                payload={"reason": "not_joined_in_time"},
                background=True,
            )
        )
        self._inflight.add(work)
        work.add_done_callback(self._inflight.discard)
        try:
            await asyncio.shield(work)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("missed_timer_failed", call_id=call_id, error=type(exc).__name__)

    async def shutdown(self) -> None:
        """Cancel every pending timer and wait for transitions already under way."""
        self._closed = True
        tasks = list(self._timers.values())
        self._timers.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._inflight:
            await asyncio.gather(*list(self._inflight), return_exceptions=True)
        pending = list(self._background)
        if pending:
            _, still = await asyncio.wait(pending, timeout=SHUTDOWN_GRACE_S)
            for task in still:
                task.cancel()
            await asyncio.gather(*still, return_exceptions=True)


# --------------------------------------------------------------------------- startup sweep


@dataclass
class SweepResult:
    missed: int = 0
    failed_overdue: int = 0
    failed_room_gone: int = 0
    orphan_rooms_deleted: int = 0
    rescheduled: int = 0
    skipped_livekit_down: bool = False


async def sweep_stale_calls(
    session_factory: async_sessionmaker[AsyncSession],
    lifecycle: CallLifecycle,
    now: datetime,
    *,
    rooms: RoomChecker | None = None,
    limit: int = SWEEP_BATCH_SIZE,
) -> SweepResult:
    """Repair what a restart left behind. Idempotent and safe with several workers: every change
    goes through the compare-and-set transition, so a call is handled by exactly one sweeper.

    - ringing and older than the missed delay: `missed`; younger: its timer is re-armed for
      the remaining time (timers live in memory only).
    - active and older than `max_duration_s` + grace: `failed` (explicit event).
    - active whose LiveKit room no longer exists: `failed`. Skipped when LiveKit cannot be
      reached (no assumption is made).

    At most `limit` rows of each kind per run (oldest first); the next run takes the rest.

    Order: every database transition and timer re-arming first (fast, no network), then the
    side effects (room delete, channel end) run as tracked background tasks: a hung LiveKit
    cannot leave a stale call `ringing`. `max_duration_s` is the profile's CURRENT value, not
    the one the call started with.
    """
    result = SweepResult()
    delay = timedelta(seconds=lifecycle.missed_delay_s)

    async with session_factory() as session:
        ringing = (
            await session.execute(
                select(Call.id, Call.created_at)
                .where(Call.status == CallStatus.RINGING.value)
                .order_by(Call.created_at)
                .limit(limit)
            )
        ).all()
        profile = await session.get(AgentProfile, "default")
        max_duration = profile.max_duration_s if profile else DEFAULT_MAX_DURATION_S
        active = (
            await session.execute(
                select(Call.id, Call.created_at, Call.started_at, Call.room_name)
                .where(Call.status == CallStatus.ACTIVE.value)
                .order_by(Call.created_at)
                .limit(limit)
            )
        ).all()

    for row in ringing:
        age = now - row.created_at
        if age >= delay:
            if await lifecycle.finish_call(
                row.id,
                CallStatus.MISSED,
                event_type="call.missed",
                payload={"reason": "not_joined_in_time", "source": "sweep"},
                background=True,
            ):
                result.missed += 1
        else:
            lifecycle.schedule_missed_timer(row.id, (delay - age).total_seconds())
            result.rescheduled += 1

    deadline = timedelta(seconds=max_duration + MAX_DURATION_GRACE_S)
    candidates: list[Any] = []
    for row in active:
        started = row.started_at or row.created_at
        if now - started >= deadline:
            if await lifecycle.finish_call(
                row.id,
                CallStatus.FAILED,
                event_type="call.failed",
                payload={"stage": "sweep", "reason": "max_duration_exceeded"},
                background=True,
            ):
                result.failed_overdue += 1
        else:
            candidates.append(row)

    if rooms is not None and candidates:
        try:
            async with asyncio.timeout(ROOM_CHECK_TIMEOUT_S):
                existing = await rooms.existing_rooms([r.room_name for r in candidates])
        except TimeoutError:
            existing = None
        if existing is None:
            result.skipped_livekit_down = True
            log.warning("sweep_livekit_unreachable")
        else:
            for row in candidates:
                started = row.started_at or row.created_at
                if row.room_name in existing or (now - started).total_seconds() < ROOM_GONE_GRACE_S:
                    continue
                if await lifecycle.finish_call(
                    row.id,
                    CallStatus.FAILED,
                    event_type="call.failed",
                    payload={"stage": "sweep", "reason": "room_gone"},
                    background=True,
                ):
                    result.failed_room_gone += 1

    if rooms is not None:
        result.orphan_rooms_deleted = await _delete_orphan_rooms(
            session_factory, lifecycle, rooms, limit
        )

    log.info(
        "sweep_done",
        orphan_rooms=result.orphan_rooms_deleted,
        missed=result.missed,
        failed_overdue=result.failed_overdue,
        failed_room_gone=result.failed_room_gone,
        rescheduled=result.rescheduled,
        livekit_down=result.skipped_livekit_down,
    )
    return result


async def _delete_orphan_rooms(
    session_factory: async_sessionmaker[AsyncSession],
    lifecycle: CallLifecycle,
    rooms: RoomChecker,
    limit: int,
) -> int:
    """Delete `call-*` rooms whose call is terminal or unknown. A call that is ringing or active
    keeps its room; rooms with any other name are never touched. Best-effort: LiveKit down or
    slow means nothing is done. At most `limit` rooms per run.

    The rooms are listed BEFORE the database is read: `start_call` commits the call row before it
    creates the room, so a room that exists at listing time always has its row visible after.
    """
    try:
        async with asyncio.timeout(ROOM_CHECK_TIMEOUT_S):
            names = await rooms.call_rooms()
    except TimeoutError:
        names = None
    if not names:
        return 0
    prefix_len = len(ROOM_PREFIX)
    by_call = {n[prefix_len:]: n for n in sorted(names)[:limit] if n.startswith(ROOM_PREFIX)}
    if not by_call:
        return 0
    async with session_factory() as session:
        rows = (
            await session.execute(
                select(Call.id, Call.status, Call.room_name).where(Call.id.in_(list(by_call)))
            )
        ).all()
    live = {
        r.id
        for r in rows
        if CallStatus(r.status) not in TERMINAL_STATUSES and r.room_name == by_call.get(r.id)
    }
    count = 0
    for call_id, room_name in by_call.items():
        if call_id in live:
            continue
        lifecycle.spawn_room_delete(room_name)
        count += 1
    return count
