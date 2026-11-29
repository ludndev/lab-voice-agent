"""T-039: side effects of terminal transitions, the missed timer and the startup sweep (offline)."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from livekit_fakes import FakeLiveKit, make_settings
from voicelab.api.main import create_app
from voicelab.channels.web import WebChannel
from voicelab.core.channels import ChannelRegistry
from voicelab.core.config import Settings
from voicelab.core.db import create_engine, create_session_factory
from voicelab.core.errors import CallNotFound, RoomFailed
from voicelab.core.models import (
    TERMINAL_STATUSES,
    AgentProfile,
    Base,
    Call,
    CallEvent,
    CallStatus,
)
from voicelab.core.seed import seed_defaults
from voicelab.core.services.calls import CallService, transition
from voicelab.core.services.lifecycle import (
    CallLifecycle,
    SweepResult,
    sweep_stale_calls,
)
from voicelab.core.services.livekit import LiveKitRoomManager

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
Factory = async_sessionmaker[AsyncSession]


class RecordingChannel(WebChannel):
    """`web` channel that records end_call and can be told to fail."""

    def __init__(self) -> None:
        self.ended: list[tuple[str, int]] = []
        self.error: Exception | None = None

    async def end_call(self, *, channel_call_id: str, duration_s: int) -> None:
        if self.error is not None:
            raise self.error
        self.ended.append((channel_call_id, duration_s))


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Env:
    def __init__(self, factory: Factory) -> None:
        self.factory = factory
        self.fake = FakeLiveKit()
        self.channel = RecordingChannel()
        self.channels = ChannelRegistry("test")
        self.channels.register(self.channel)
        self.settings = make_settings()
        self.rooms = LiveKitRoomManager(self.fake, factory, self.settings)
        self.clock = Clock()
        self.slept: list[float] = []
        self.gate = asyncio.Event()
        self.lifecycle = CallLifecycle(
            factory, self.channels, self.rooms, clock=self.clock, sleep=self._sleep
        )

    async def _sleep(self, delay: float) -> None:
        self.slept.append(delay)
        await self.gate.wait()

    async def new_call(
        self,
        status: CallStatus = CallStatus.RINGING,
        *,
        channel_call_id: str | None = "web-1",
        created: datetime = T0,
        started: datetime | None = None,
        room: bool = True,
    ) -> Call:
        async with self.factory() as s, s.begin():
            call = Call(
                channel="web",
                channel_user_id="U1",
                room_name="call-x",
                status=status.value,
                channel_call_id=channel_call_id,
                created_at=created,
                started_at=started,
            )
            s.add(call)
            await s.flush()
            call.room_name = f"call-{call.id}"
        if room:
            await self.fake.create_room(
                name=call.room_name, empty_timeout=1, departure_timeout=1, max_participants=2
            )
        return call

    async def status(self, call_id: str) -> str:
        async with self.factory() as s:
            return (await s.execute(select(Call.status).where(Call.id == call_id))).scalar_one()

    async def events(self, call_id: str) -> list[str]:
        async with self.factory() as s:
            rows = await s.scalars(
                select(CallEvent.type).where(CallEvent.call_id == call_id).order_by(CallEvent.at)
            )
            return list(rows)

    async def activate(self, call_id: str) -> bool:
        async with self.factory() as s, s.begin():
            applied = await transition(
                s, call_id, CallStatus.ACTIVE, event_type="call.active", now=self.clock()
            )
        self.lifecycle.cancel_timer(call_id)
        return applied


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[tuple[AsyncEngine, Factory]]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'lc.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = create_session_factory(engine)
    async with factory() as s:
        await seed_defaults(s)
    yield engine, factory
    await engine.dispose()


@pytest.fixture
def env(db: tuple[AsyncEngine, Factory]) -> Env:
    return Env(db[1])


async def settle(env: Env) -> None:
    """Let the (instant) timers run to completion."""
    env.gate.set()
    for _ in range(5):
        await asyncio.sleep(0)
    while env.lifecycle.pending_timers() or env.lifecycle._inflight:  # noqa: ASYNC110
        await asyncio.sleep(0.005)
    await env.lifecycle.drain()


# ------------------------------------------------------------------ side effects


@pytest.mark.parametrize("to", [CallStatus.MISSED, CallStatus.REJECTED, CallStatus.FAILED])
async def test_terminal_from_ringing_deletes_room_and_ends_channel_call(
    env: Env, to: CallStatus
) -> None:
    call = await env.new_call()
    assert await env.lifecycle.finish_call(call.id, to, event_type=f"call.{to.value}")
    assert call.room_name not in env.fake.rooms
    assert env.channel.ended == [("web-1", 0)]
    assert await env.status(call.id) == to.value


async def test_completed_reports_the_duration(env: Env) -> None:
    call = await env.new_call(CallStatus.ACTIVE, started=T0)
    env.clock.now = T0 + timedelta(seconds=95)
    assert await env.lifecycle.finish_call(call.id, CallStatus.COMPLETED, event_type="call.done")
    assert env.channel.ended == [("web-1", 95)]
    assert env.fake.rooms == {}


async def test_no_channel_call_when_channel_call_id_is_none(env: Env) -> None:
    call = await env.new_call(channel_call_id=None)
    assert await env.lifecycle.finish_call(call.id, CallStatus.MISSED, event_type="call.missed")
    assert env.fake.rooms == {}  # the room is still cleaned
    assert env.channel.ended == []
    assert "channel.end_failed" not in await env.events(call.id)


async def test_second_finisher_loses_and_does_nothing(env: Env) -> None:
    call = await env.new_call()
    assert await env.lifecycle.finish_call(call.id, CallStatus.REJECTED, event_type="call.rejected")
    assert not await env.lifecycle.finish_call(call.id, CallStatus.MISSED, event_type="call.missed")
    assert env.channel.ended == [("web-1", 0)]
    assert await env.status(call.id) == "rejected"
    assert env.fake.deleted == [call.room_name]


async def test_unknown_call_and_non_terminal_target(env: Env) -> None:
    with pytest.raises(CallNotFound):
        await env.lifecycle.finish_call("nope", CallStatus.MISSED, event_type="call.missed")
    with pytest.raises(ValueError):
        await env.lifecycle.finish_call("nope", CallStatus.ACTIVE, event_type="x")


async def test_run_side_effects_ignores_live_calls_and_unknown_ids(env: Env) -> None:
    call = await env.new_call()
    await env.lifecycle.run_side_effects(call.id)
    await env.lifecycle.run_side_effects("nope")
    assert call.room_name in env.fake.rooms
    assert env.channel.ended == []


async def test_side_effect_failures_never_raise_and_are_recorded(env: Env) -> None:
    from voicelab.core.services.livekit import LiveKitError

    call = await env.new_call()
    env.fake.fail["delete_room"] = LiveKitError("delete_room", code="unavailable", status=503)
    env.channel.error = RuntimeError("boom with a token-ish detail")
    assert await env.lifecycle.finish_call(call.id, CallStatus.FAILED, event_type="call.failed")
    assert await env.status(call.id) == "failed"
    events = await env.events(call.id)
    assert "room.delete_failed" in events and "channel.end_failed" in events
    async with env.factory() as s:
        payloads = [
            p
            for p in await s.scalars(select(CallEvent.payload).where(CallEvent.call_id == call.id))
        ]
    assert {"error": "RuntimeError"} in payloads
    assert "boom" not in str(payloads)


async def test_channel_unknown_or_hanging_is_contained(env: Env, monkeypatch: Any) -> None:
    import voicelab.core.services.lifecycle as lc

    monkeypatch.setattr(lc, "SIDE_EFFECT_TIMEOUT_S", 0.05)
    call = await env.new_call()

    async def hang(**_: Any) -> None:
        await asyncio.sleep(5)

    env.channel.end_call = hang  # type: ignore[method-assign]
    assert await env.lifecycle.finish_call(call.id, CallStatus.MISSED, event_type="call.missed")
    assert "channel.end_failed" in await env.events(call.id)

    other = await env.new_call()
    async with env.factory() as s, s.begin():
        row = await s.get(Call, other.id)
        assert row is not None
        row.channel = "ghost"
    assert await env.lifecycle.finish_call(other.id, CallStatus.MISSED, event_type="call.missed")
    assert "channel.end_failed" in await env.events(other.id)


# ------------------------------------------------------------------ missed timer


async def test_timer_fires_after_60s_and_cleans_up(env: Env) -> None:
    call = await env.new_call()
    env.lifecycle.schedule_missed_timer(call.id)
    await asyncio.sleep(0)
    assert env.slept == [60.0]
    assert env.lifecycle.pending_timers() == {call.id}
    assert await env.status(call.id) == "ringing"  # not yet
    await settle(env)
    assert await env.status(call.id) == "missed"
    assert call.room_name not in env.fake.rooms
    assert env.channel.ended == [("web-1", 0)]
    assert "call.missed" in await env.events(call.id)
    assert env.lifecycle.pending_timers() == set()


async def test_timer_skips_channel_when_no_channel_call_id(env: Env) -> None:
    call = await env.new_call(channel_call_id=None)
    env.lifecycle.schedule_missed_timer(call.id)
    await settle(env)
    assert await env.status(call.id) == "missed"
    assert env.fake.rooms == {}
    assert env.channel.ended == []


async def test_timer_cancelled_when_call_becomes_active(env: Env) -> None:
    call = await env.new_call()
    env.lifecycle.schedule_missed_timer(call.id)
    await asyncio.sleep(0)
    assert await env.activate(call.id)
    await settle(env)
    assert await env.status(call.id) == "active"
    assert call.room_name in env.fake.rooms
    assert env.channel.ended == []
    assert env.lifecycle.pending_timers() == set()


async def test_timer_cancelled_on_terminal_state(env: Env) -> None:
    call = await env.new_call()
    env.lifecycle.schedule_missed_timer(call.id)
    await asyncio.sleep(0)
    await env.lifecycle.finish_call(call.id, CallStatus.REJECTED, event_type="call.rejected")
    assert env.lifecycle.pending_timers() == set()
    await settle(env)
    assert await env.status(call.id) == "rejected"
    assert env.channel.ended == [("web-1", 0)]  # once, not twice


async def test_rescheduling_replaces_the_timer(env: Env) -> None:
    call = await env.new_call()
    env.lifecycle.schedule_missed_timer(call.id)
    env.lifecycle.schedule_missed_timer(call.id, delay=5)
    await asyncio.sleep(0)
    assert env.slept == [5]
    assert len(env.lifecycle.pending_timers()) == 1
    await settle(env)
    assert env.channel.ended == [("web-1", 0)]


async def test_shutdown_cancels_pending_timers_and_blocks_new_ones(env: Env) -> None:
    calls = [await env.new_call() for _ in range(3)]
    for c in calls:
        env.lifecycle.schedule_missed_timer(c.id)
    await asyncio.sleep(0)
    await env.lifecycle.shutdown()
    assert env.lifecycle.pending_timers() == set()
    env.gate.set()
    await asyncio.sleep(0.01)
    for c in calls:
        assert await env.status(c.id) == "ringing"  # untouched: the sweep will see them
    env.lifecycle.schedule_missed_timer(calls[0].id)
    assert env.lifecycle.pending_timers() == set()


async def test_timer_with_real_short_sleep(db: tuple[AsyncEngine, Factory]) -> None:
    env = Env(db[1])
    lifecycle = CallLifecycle(
        env.factory, env.channels, env.rooms, clock=env.clock, missed_delay_s=0.05
    )
    call = await env.new_call()
    lifecycle.schedule_missed_timer(call.id)
    await asyncio.sleep(0.3)
    assert await env.status(call.id) == "missed"
    await lifecycle.shutdown()


@pytest.mark.parametrize("round_", range(50))
async def test_join_racing_the_timer_has_exactly_one_winner(
    db: tuple[AsyncEngine, Factory], round_: int
) -> None:
    env = Env(db[1])
    env.gate.set()  # the timer's sleep ends at once
    call = await env.new_call()
    env.lifecycle.schedule_missed_timer(call.id)
    timer = env.lifecycle._timers[call.id]

    async def join() -> bool | Exception:
        try:
            return await env.activate(call.id)
        except Exception as exc:  # InvalidTransition when the timer won
            return exc

    if round_ % 2:
        await asyncio.sleep(0)  # vary the interleaving
    joined, _ = await asyncio.gather(join(), asyncio.wait([timer]))
    await settle(env)
    final = await env.status(call.id)
    assert final in {"active", "missed"}
    if final == "active":
        assert joined is True
        assert call.room_name in env.fake.rooms
        assert env.channel.ended == []
    else:
        assert isinstance(joined, Exception)
        assert call.room_name not in env.fake.rooms
        assert env.channel.ended == [("web-1", 0)]


# ------------------------------------------------------------------ scenario C


async def test_scenario_c_missed_then_rejected_leaves_no_orphan(env: Env) -> None:
    """No join for 60 s, then the call is refused: missed then rejected is a no-op, nothing
    is left open on either side."""
    service = CallService(env.factory, env.channels, env.settings, rooms=env.rooms, clock=env.clock)
    started = await service.start_call(
        channel="web", user_id="U1", conversation_id=None, reason="test"
    )
    assert started.channel_call_id is not None
    assert len(env.fake.rooms) == 1 and len(env.fake.dispatches) == 1
    env.lifecycle.schedule_missed_timer(started.call_id)
    await settle(env)
    assert await env.status(started.call_id) == "missed"
    assert env.fake.rooms == {}
    assert env.channel.ended == [(started.channel_call_id, 0)]

    await service.mark_rejected(channel_call_id=started.channel_call_id, user_id="U1")
    assert await env.status(started.call_id) == "missed"  # not rejected afterwards
    assert env.fake.rooms == {}
    assert env.channel.ended == [(started.channel_call_id, 0)]
    async with env.factory() as s:
        live = list(await s.scalars(select(Call.id).where(Call.status.in_(["ringing", "active"]))))
    assert live == []


async def test_scenario_c_rejected_without_a_channel_call(env: Env) -> None:
    call = await env.new_call(channel_call_id=None)
    env.lifecycle.schedule_missed_timer(call.id)
    await asyncio.sleep(0)
    await env.lifecycle.finish_call(call.id, CallStatus.REJECTED, event_type="call.rejected")
    await settle(env)
    assert await env.status(call.id) == "rejected"
    assert env.fake.rooms == {} and env.channel.ended == []


# ------------------------------------------------------------------ startup sweep


async def sweep(env: Env, now: datetime, **kw: Any) -> SweepResult:
    result = await sweep_stale_calls(env.factory, env.lifecycle, now, rooms=env.rooms, **kw)
    await env.lifecycle.drain()
    return result


async def test_sweep_stale_ringing_becomes_missed(env: Env) -> None:
    stale = await env.new_call(created=T0 - timedelta(seconds=61))
    edge = await env.new_call(created=T0 - timedelta(seconds=60))
    result = await sweep(env, T0)
    assert result.missed == 2
    for c in (stale, edge):
        assert await env.status(c.id) == "missed"
        assert c.room_name not in env.fake.rooms
    assert sorted(env.channel.ended) == [("web-1", 0), ("web-1", 0)]


async def test_sweep_rearms_the_timer_of_a_young_ringing_call(env: Env) -> None:
    young = await env.new_call(created=T0 - timedelta(seconds=20))
    result = await sweep(env, T0)
    assert result.missed == 0 and result.rescheduled == 1
    await asyncio.sleep(0)
    assert env.slept == [40.0]
    assert await env.status(young.id) == "ringing"
    await settle(env)
    assert await env.status(young.id) == "missed"


async def test_sweep_active_overdue_is_failed_with_event(env: Env) -> None:
    # max_duration 600 s + 60 s grace
    overdue = await env.new_call(CallStatus.ACTIVE, started=T0 - timedelta(seconds=660))
    fine = await env.new_call(CallStatus.ACTIVE, started=T0 - timedelta(seconds=659))
    result = await sweep(env, T0)
    assert result.failed_overdue == 1
    assert await env.status(overdue.id) == "failed"
    assert await env.status(fine.id) == "active"
    assert overdue.room_name not in env.fake.rooms
    assert fine.room_name in env.fake.rooms
    async with env.factory() as s:
        payload = (
            await s.execute(
                select(CallEvent.payload).where(
                    CallEvent.call_id == overdue.id, CallEvent.type == "call.failed"
                )
            )
        ).scalar_one()
    assert payload["stage"] == "sweep" and payload["reason"] == "max_duration_exceeded"


async def test_sweep_uses_the_current_max_duration(env: Env) -> None:
    async with env.factory() as s, s.begin():
        profile = await s.get(AgentProfile, "default")
        assert profile is not None
        profile.max_duration_s = 30
    call = await env.new_call(CallStatus.ACTIVE, started=T0 - timedelta(seconds=100))
    await sweep(env, T0)
    assert await env.status(call.id) == "failed"


async def test_sweep_active_whose_room_is_gone_is_failed(env: Env) -> None:
    gone = await env.new_call(CallStatus.ACTIVE, started=T0 - timedelta(seconds=120), room=False)
    alive = await env.new_call(CallStatus.ACTIVE, started=T0 - timedelta(seconds=120))
    just_joined = await env.new_call(
        CallStatus.ACTIVE, started=T0 - timedelta(seconds=5), room=False
    )
    result = await sweep(env, T0)
    assert result.failed_room_gone == 1
    assert await env.status(gone.id) == "failed"
    assert await env.status(alive.id) == "active"
    assert await env.status(just_joined.id) == "active"  # within the grace period
    assert env.channel.ended == [("web-1", 120)]


async def test_sweep_tolerates_livekit_down(env: Env) -> None:
    from voicelab.core.services.livekit import LiveKitError

    env.fake.fail["list_rooms"] = LiveKitError("list_rooms", code="ClientConnectorError")
    gone = await env.new_call(CallStatus.ACTIVE, started=T0 - timedelta(seconds=120), room=False)
    stale = await env.new_call(created=T0 - timedelta(seconds=90))
    result = await sweep(env, T0)
    assert result.skipped_livekit_down
    assert await env.status(gone.id) == "active"  # no assumption made
    assert await env.status(stale.id) == "missed"  # the rest of the sweep still ran


async def test_sweep_without_room_checker_skips_room_check(env: Env) -> None:
    gone = await env.new_call(CallStatus.ACTIVE, started=T0 - timedelta(seconds=120), room=False)
    await sweep_stale_calls(env.factory, env.lifecycle, T0)
    await env.lifecycle.drain()
    assert await env.status(gone.id) == "active"


async def test_sweep_is_idempotent_and_ignores_terminal_calls(env: Env) -> None:
    stale = await env.new_call(created=T0 - timedelta(seconds=300))
    done = await env.new_call(CallStatus.COMPLETED, created=T0 - timedelta(seconds=300))
    first = await sweep(env, T0)
    second = await sweep(env, T0)
    assert first.missed == 1 and second == SweepResult()
    assert await env.status(done.id) == "completed"
    assert env.channel.ended == [("web-1", 0)]
    assert await env.status(stale.id) == "missed"


async def test_two_concurrent_sweeps_handle_each_call_once(
    db: tuple[AsyncEngine, Factory],
) -> None:
    env = Env(db[1])
    other = CallLifecycle(env.factory, env.channels, env.rooms, clock=env.clock, sleep=env._sleep)
    ringing = [await env.new_call(created=T0 - timedelta(seconds=90)) for _ in range(5)]
    overdue = [
        await env.new_call(CallStatus.ACTIVE, started=T0 - timedelta(seconds=900)) for _ in range(5)
    ]
    a, b = await asyncio.gather(
        sweep_stale_calls(env.factory, env.lifecycle, T0, rooms=env.rooms),
        sweep_stale_calls(env.factory, other, T0, rooms=env.rooms),
    )
    await env.lifecycle.drain()
    await other.drain()
    assert a.missed + b.missed == 5
    assert a.failed_overdue + b.failed_overdue == 5
    assert len(env.channel.ended) == 10  # each call ended once on the channel
    for c in ringing:
        assert await env.status(c.id) == "missed"
    for c in overdue:
        assert await env.status(c.id) == "failed"
    assert env.fake.rooms == {}


async def test_sweep_batch_is_bounded(env: Env) -> None:
    for _ in range(5):
        await env.new_call(created=T0 - timedelta(seconds=90))
    first = await sweep(env, T0, limit=2)
    assert first.missed == 2
    second = await sweep(env, T0, limit=2)
    third = await sweep(env, T0, limit=2)
    assert (second.missed, third.missed) == (2, 1)


async def test_no_live_call_is_left_with_a_room_after_the_sweep(env: Env) -> None:
    for i in range(4):
        await env.new_call(created=T0 - timedelta(seconds=100 + i))
        await env.new_call(CallStatus.ACTIVE, started=T0 - timedelta(seconds=1000 + i))
    await sweep(env, T0)
    async with env.factory() as s:
        statuses = {CallStatus(v) for v in await s.scalars(select(Call.status))}
    assert statuses <= TERMINAL_STATUSES
    assert env.fake.rooms == {}


# ------------------------------------------------------------------ API startup wiring


async def test_lifespan_runs_the_sweep_and_closes_everything(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'api.db'}"
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url=db_url,
        admin_api_key="k" * 40,
        livekit_url="ws://127.0.0.1:1",  # refused at once: LiveKit is "down"
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        assert isinstance(app.state.lifecycle, CallLifecycle)
        factory: Factory = app.state.session_factory
        async with factory() as s, s.begin():
            s.add(
                Call(
                    id="01STALE0000000000000000000",
                    channel="web",
                    channel_user_id="U1",
                    room_name="call-01STALE0000000000000000000",
                    created_at=datetime.now(UTC) - timedelta(minutes=10),
                )
            )
    # Second start: the sweep sees the stale ringing call (and LiveKit being down is tolerated).
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        await app.state.sweep_task
        await app.state.lifecycle.drain()
        factory = app.state.session_factory
        async with factory() as s:
            status = (
                await s.execute(select(Call.status).where(Call.id == "01STALE0000000000000000000"))
            ).scalar_one()
        assert status == "missed"
        lifecycle: CallLifecycle = app.state.lifecycle
    assert lifecycle.pending_timers() == set()


def test_create_app_does_not_touch_livekit_or_the_database(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'never.db'}",
        admin_api_key="k" * 40,
    )
    app = create_app(settings)
    assert not hasattr(app.state, "lifecycle")
    assert not (tmp_path / "never.db").exists()


# ------------------------------------------------------------------ hung LiveKit, background work


async def test_hung_delete_room_does_not_leave_stale_calls_ringing(
    env: Env, monkeypatch: Any
) -> None:
    import voicelab.core.services.lifecycle as lc

    monkeypatch.setattr(lc, "SIDE_EFFECT_TIMEOUT_S", 0.2)

    async def hang(name: str) -> None:
        await asyncio.sleep(30)

    env.fake.delete_room = hang  # type: ignore[method-assign]
    stale = [await env.new_call(created=T0 - timedelta(seconds=90)) for _ in range(5)]
    young = await env.new_call(created=T0 - timedelta(seconds=20))
    loop = asyncio.get_running_loop()
    start = loop.time()
    result = await sweep(env, T0)  # drains: bounded by the 0.2 s side effect timeout
    assert result.missed == 5 and result.rescheduled == 1
    for c in stale:
        assert await env.status(c.id) == "missed"
    assert await env.status(young.id) == "ringing"
    assert env.lifecycle.pending_timers() == {young.id}
    assert loop.time() - start < 5
    assert len(env.channel.ended) == 5  # channel end still ran after the room delete timed out
    await env.lifecycle.shutdown()


async def test_sweep_returns_before_side_effects_finish(env: Env) -> None:
    release = asyncio.Event()

    async def slow_delete(name: str) -> None:
        await release.wait()

    env.fake.delete_room = slow_delete  # type: ignore[method-assign]
    calls = [await env.new_call(created=T0 - timedelta(seconds=90)) for _ in range(12)]
    result = await sweep_stale_calls(env.factory, env.lifecycle, T0, rooms=env.rooms)
    assert result.missed == 12  # returned while every delete is still blocked
    for c in calls:
        assert await env.status(c.id) == "missed"
    assert env.channel.ended == []
    release.set()
    await env.lifecycle.drain()
    assert len(env.channel.ended) == 12


async def test_side_effect_concurrency_is_bounded(env: Env) -> None:
    running = 0
    peak = 0
    release = asyncio.Event()

    async def slow_delete(name: str) -> None:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await release.wait()
        running -= 1

    env.fake.delete_room = slow_delete  # type: ignore[method-assign]
    for _ in range(20):
        c = await env.new_call(created=T0 - timedelta(seconds=90))
        await env.lifecycle.finish_call(
            c.id, CallStatus.MISSED, event_type="call.missed", background=True
        )
    for _ in range(20):
        await asyncio.sleep(0.01)
    assert peak == 8
    release.set()
    await env.lifecycle.drain()
    assert len(env.channel.ended) == 20


async def test_shutdown_cancels_hung_side_effects_without_task_leaks(
    env: Env, monkeypatch: Any
) -> None:
    import voicelab.core.services.lifecycle as lc

    monkeypatch.setattr(lc, "SHUTDOWN_GRACE_S", 0.05)

    async def hang(name: str) -> None:
        await asyncio.sleep(60)

    env.fake.delete_room = hang  # type: ignore[method-assign]
    before = set(asyncio.all_tasks())
    call = await env.new_call(created=T0 - timedelta(seconds=90))
    await env.lifecycle.finish_call(
        call.id, CallStatus.MISSED, event_type="call.missed", background=True
    )
    await asyncio.sleep(0.01)
    assert env.lifecycle._background
    await env.lifecycle.shutdown()
    assert not env.lifecycle._background
    assert await env.status(call.id) == "missed"
    leaked = [t for t in asyncio.all_tasks() - before if not t.done()]
    assert leaked == []
    env.lifecycle.spawn_side_effects(call.id)  # closed: nothing is spawned
    assert not env.lifecycle._background


async def test_cancel_timer_does_not_interrupt_a_timer_already_finishing(env: Env) -> None:
    release = asyncio.Event()

    async def slow_delete(name: str) -> None:
        await release.wait()

    env.fake.delete_room = slow_delete  # type: ignore[method-assign]
    call = await env.new_call()
    env.lifecycle.schedule_missed_timer(call.id)
    env.gate.set()
    for _ in range(20):
        await asyncio.sleep(0.005)
    assert await env.status(call.id) == "missed"  # transition done, side effects in flight
    assert env.lifecycle.cancel_timer(call.id) is False
    release.set()
    await settle(env)
    assert env.channel.ended == [("web-1", 0)]


async def test_call_service_delegates_reject_and_fail_to_the_lifecycle(env: Env) -> None:
    service = CallService(
        env.factory, env.channels, env.settings, rooms=env.rooms, lifecycle=env.lifecycle
    )
    started = await service.start_call(
        channel="web", user_id="U1", conversation_id=None, reason=None
    )
    assert started.channel_call_id is not None
    await service.mark_rejected(channel_call_id=started.channel_call_id, user_id="U1")
    await env.lifecycle.drain()
    assert await env.status(started.call_id) == "rejected"
    assert env.fake.rooms == {}
    assert env.channel.ended == [(started.channel_call_id, 0)]  # channel end, via the lifecycle
    await service.mark_rejected(channel_call_id=started.channel_call_id, user_id="U1")
    await env.lifecycle.drain()
    assert env.channel.ended == [(started.channel_call_id, 0)]  # replay is a no-op

    bad_settings = make_settings(stt_model="")
    bad = CallService(
        env.factory,
        env.channels,
        bad_settings,
        rooms=LiveKitRoomManager(env.fake, env.factory, bad_settings),
        lifecycle=env.lifecycle,
    )
    with pytest.raises(RoomFailed):
        await bad.start_call(channel="web", user_id="U1", conversation_id=None, reason=None)
    await env.lifecycle.drain()
    assert env.fake.rooms == {}
    assert env.channel.ended == [(started.channel_call_id, 0)]  # no channel call to end yet
    async with env.factory() as s:
        payload = (
            await s.execute(select(CallEvent.payload).where(CallEvent.type == "call.failed"))
        ).scalar_one()
    assert payload["stage"] == "dispatch"


async def test_reject_ignores_wrong_user_with_lifecycle(env: Env) -> None:
    service = CallService(
        env.factory, env.channels, env.settings, rooms=env.rooms, lifecycle=env.lifecycle
    )
    started = await service.start_call(
        channel="web", user_id="U1", conversation_id=None, reason=None
    )
    assert started.channel_call_id is not None
    await service.mark_rejected(channel_call_id=started.channel_call_id, user_id="OTHER")
    assert await env.status(started.call_id) == "ringing"


# ------------------------------------------------------------------ orphan room reconciliation


async def add_room(env: Env, name: str) -> None:
    await env.fake.create_room(name=name, empty_timeout=1, departure_timeout=1, max_participants=1)


async def test_sweep_deletes_rooms_of_terminal_and_unknown_calls_only(env: Env) -> None:
    terminal = await env.new_call(CallStatus.MISSED, created=T0 - timedelta(seconds=300))
    active = await env.new_call(CallStatus.ACTIVE, started=T0 - timedelta(seconds=100))
    ringing = await env.new_call(created=T0 - timedelta(seconds=10))
    await add_room(env, "call-01UNKNOWN0000000000000000")
    await add_room(env, "lobby")  # foreign room: never touched
    await add_room(env, "callme")  # prefix is `call-`, not `call`
    result = await sweep(env, T0)
    assert result.orphan_rooms_deleted == 2
    assert set(env.fake.rooms) == {active.room_name, ringing.room_name, "lobby", "callme"}
    assert terminal.room_name in env.fake.deleted
    assert env.channel.ended == []  # reconciliation never touches the channel


async def test_orphan_reconciliation_tolerates_livekit_down(env: Env) -> None:
    from voicelab.core.services.livekit import LiveKitError

    await add_room(env, "call-01UNKNOWN0000000000000000")
    env.fake.fail["list_rooms"] = LiveKitError("list_rooms", code="ClientConnectorError")
    result = await sweep(env, T0)
    assert result.orphan_rooms_deleted == 0
    assert "call-01UNKNOWN0000000000000000" in env.fake.rooms


async def test_orphan_reconciliation_is_bounded_and_timeboxed(env: Env, monkeypatch: Any) -> None:
    import voicelab.core.services.lifecycle as lc

    for i in range(5):
        await add_room(env, f"call-01UNKNOWN000000000000000{i}")
    result = await sweep(env, T0, limit=3)
    assert result.orphan_rooms_deleted == 3
    assert len(env.fake.rooms) == 2
    assert (await sweep(env, T0, limit=3)).orphan_rooms_deleted == 2

    monkeypatch.setattr(lc, "ROOM_CHECK_TIMEOUT_S", 0.05)

    async def hang(names: Any) -> set[str]:
        await asyncio.sleep(30)
        return set()

    await add_room(env, "call-01UNKNOWN0000000000000009")
    env.fake.list_room_names = hang  # type: ignore[method-assign]
    assert (await sweep(env, T0)).orphan_rooms_deleted == 0


async def test_orphan_delete_failure_is_swallowed(env: Env) -> None:
    from voicelab.core.services.livekit import LiveKitError

    await add_room(env, "call-01UNKNOWN0000000000000000")
    env.fake.fail["delete_room"] = LiveKitError("delete_room", code="internal", status=500)
    result = await sweep(env, T0)
    assert result.orphan_rooms_deleted == 1  # attempted, failure logged only
    assert "call-01UNKNOWN0000000000000000" in env.fake.rooms


async def test_room_of_a_terminal_call_left_by_a_failed_cleanup_is_deleted(env: Env) -> None:
    call = await env.new_call(CallStatus.MISSED, created=T0 - timedelta(seconds=300), room=False)
    await add_room(env, f"call-{call.id}")
    assert (await sweep(env, T0)).orphan_rooms_deleted == 1


async def test_shutdown_is_bounded_with_a_timer_firing_over_a_hung_livekit(
    env: Env, monkeypatch: Any
) -> None:
    import voicelab.core.services.lifecycle as lc

    monkeypatch.setattr(lc, "SHUTDOWN_GRACE_S", 0.05)

    async def hang(name: str) -> None:
        await asyncio.sleep(60)

    env.fake.delete_room = hang  # type: ignore[method-assign]
    call = await env.new_call()
    env.lifecycle.schedule_missed_timer(call.id)
    env.gate.set()
    await asyncio.sleep(0.05)
    loop = asyncio.get_running_loop()
    start = loop.time()
    await env.lifecycle.shutdown()
    assert loop.time() - start < 2
    assert await env.status(call.id) == "missed"
