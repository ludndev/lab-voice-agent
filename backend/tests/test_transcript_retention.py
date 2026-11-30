"""Transcript retention purge (T-034): boundaries, active calls, batches, idempotence, loop."""

from __future__ import annotations

import asyncio
import functools
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select
from structlog.testing import capture_logs

from test_agent_recorder import Db
from voicelab.core.db import create_engine, create_session_factory
from voicelab.core.models import Base, Call, CallEvent, CallStatus, TranscriptTurn, new_id
from voicelab.core.services.retention import (
    PURGE_EVENT,
    purge_transcripts,
    run_purge_loop,
)

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
SECRET = "ZZ-PURGE-SECRET-TEXT"


def bounded(fn: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> None:
        async with asyncio.timeout(60):
            await fn(*args, **kwargs)

    return wrapper


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Db]:
    d = Db(tmp_path / "purge.db")
    await d.create_schema()
    yield d
    await d.engine.dispose()


async def add_turns(db: Db, call_id: str, n: int) -> None:
    async with db.factory() as s, s.begin():
        for i in range(n):
            s.add(TranscriptTurn(call_id=call_id, role="user", text=SECRET, at_ms=i))


async def count(db: Db, call_id: str) -> int:
    async with db.factory() as s:
        return (
            await s.scalar(
                select(func.count())
                .select_from(TranscriptTurn)
                .where(TranscriptTurn.call_id == call_id)
            )
        ) or 0


@bounded
async def test_boundary_is_strictly_older_than_the_retention(db: Db) -> None:
    just_over = await db.add_call(CallStatus.COMPLETED, NOW - timedelta(days=30, seconds=1))
    exactly = await db.add_call(CallStatus.COMPLETED, NOW - timedelta(days=30))
    recent = await db.add_call(CallStatus.COMPLETED, NOW - timedelta(days=29, hours=23))
    for cid in (just_over, exactly, recent):
        await add_turns(db, cid, 3)
    removed = await purge_transcripts(db.factory, 30, NOW)
    assert removed == 3
    assert [await count(db, c) for c in (just_over, exactly, recent)] == [0, 3, 3]


@bounded
async def test_every_terminal_status_is_purged_but_never_live_calls(db: Db) -> None:
    old = NOW - timedelta(days=90)
    ids = {s: await db.add_call(s, old if s.value in _TERMINAL else None) for s in CallStatus}
    # a live call whose ended_at is (wrongly) set and old must still be left alone
    ids_live_with_end = await db.add_call(CallStatus.ACTIVE, old)
    ringing_old = await db.add_call(CallStatus.RINGING, old)
    for cid in [*ids.values(), ids_live_with_end, ringing_old]:
        await add_turns(db, cid, 2)
    await purge_transcripts(db.factory, 30, NOW)
    for status, cid in ids.items():
        expected = 0 if status.value in _TERMINAL else 2
        assert await count(db, cid) == expected, status
    assert await count(db, ids_live_with_end) == 2
    assert await count(db, ringing_old) == 2


_TERMINAL = {"completed", "missed", "rejected", "failed"}


@bounded
async def test_finished_call_without_end_time_is_kept(db: Db) -> None:
    cid = await db.add_call(CallStatus.COMPLETED, None)
    await add_turns(db, cid, 2)
    assert await purge_transcripts(db.factory, 1, NOW) == 0
    assert await count(db, cid) == 2


@bounded
async def test_zero_retention_keeps_everything(db: Db) -> None:
    cid = await db.add_call(CallStatus.COMPLETED, NOW - timedelta(days=4000))
    await add_turns(db, cid, 2)
    assert await purge_transcripts(db.factory, 0, NOW) == 0
    assert await count(db, cid) == 2


@bounded
async def test_batches_events_and_idempotence(db: Db) -> None:
    a = await db.add_call(CallStatus.COMPLETED, NOW - timedelta(days=40))
    b = await db.add_call(CallStatus.FAILED, NOW - timedelta(days=50))
    await add_turns(db, a, 7)
    await add_turns(db, b, 5)
    with capture_logs() as logs:
        removed = await purge_transcripts(db.factory, 30, NOW, batch_size=4)
    assert removed == 12
    assert await count(db, a) == 0 and await count(db, b) == 0
    # one or more events per call whose counts add up; never any text
    for cid, n in ((a, 7), (b, 5)):
        events = await db.events(cid, PURGE_EVENT)
        assert sum(e["turns"] for e in events) == n
        assert all(set(e) == {"turns", "reason"} for e in events)
    async with db.factory() as s:
        payloads = (await s.scalars(select(CallEvent.payload))).all()
    assert SECRET not in str(payloads) and SECRET not in repr(logs)
    # the call rows stay
    async with db.factory() as s:
        assert await s.scalar(select(func.count()).select_from(Call)) == 2
    # second run: nothing left, no new event
    before = len(await db.events(a, PURGE_EVENT))
    assert await purge_transcripts(db.factory, 30, NOW, batch_size=4) == 0
    assert len(await db.events(a, PURGE_EVENT)) == before


@bounded
async def test_max_batches_bounds_a_run_and_the_next_run_continues(db: Db) -> None:
    cid = await db.add_call(CallStatus.COMPLETED, NOW - timedelta(days=40))
    await add_turns(db, cid, 10)
    assert await purge_transcripts(db.factory, 30, NOW, batch_size=3, max_batches=2) == 6
    assert await count(db, cid) == 4
    assert await purge_transcripts(db.factory, 30, NOW, batch_size=3, max_batches=2) == 4


@bounded
async def test_two_purgers_racing_delete_each_row_once(db: Db) -> None:
    cid = await db.add_call(CallStatus.COMPLETED, NOW - timedelta(days=40))
    await add_turns(db, cid, 40)
    other = Db(db.path)
    try:
        results = await asyncio.gather(
            purge_transcripts(db.factory, 30, NOW, batch_size=5),
            purge_transcripts(other.factory, 30, NOW, batch_size=5),
            return_exceptions=True,
        )
    finally:
        await other.engine.dispose()
    # SQLite may report "database is locked" to the loser of a write race: that is a failed run
    # (the loop logs it and runs again), never a corrupted count.
    done = [r for r in results if isinstance(r, int)]
    assert done and sum(done) <= 40
    await purge_transcripts(db.factory, 30, NOW)  # the next hourly run finishes the job
    assert await count(db, cid) == 0
    events = await db.events(cid, PURGE_EVENT)
    assert sum(e["turns"] for e in events) == 40  # each deleted row is counted exactly once


@bounded
async def test_loop_runs_at_start_then_every_interval_and_survives_failures(db: Db) -> None:
    cid = await db.add_call(CallStatus.COMPLETED, NOW - timedelta(days=40))
    await add_turns(db, cid, 2)
    sleeps: list[float] = []
    gate = asyncio.Event()

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        gate.set()
        await asyncio.sleep(3600)

    clock_now = {"v": NOW}
    task = asyncio.create_task(
        run_purge_loop(db.factory, 30, lambda: clock_now["v"], interval_s=123.0, sleep=sleep)
    )
    await gate.wait()
    assert await count(db, cid) == 0  # purged on startup
    assert sleeps == [123.0]
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@bounded
async def test_loop_survives_a_database_error_and_logs_the_class_only() -> None:
    class Boom:
        def __call__(self) -> Any:
            raise RuntimeError(SECRET)

    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            raise asyncio.CancelledError

    with capture_logs() as logs, pytest.raises(asyncio.CancelledError):
        await run_purge_loop(Boom(), 30, lambda: NOW, sleep=sleep)  # type: ignore[arg-type]
    assert len(sleeps) == 2  # kept going after the first failure
    assert [e["error"] for e in logs if e["event"] == "transcript_purge_failed"] == [
        "RuntimeError",
        "RuntimeError",
    ]
    assert SECRET not in repr(logs)


@bounded
async def test_loop_is_off_when_retention_is_zero(db: Db) -> None:
    await asyncio.wait_for(run_purge_loop(db.factory, 0, lambda: NOW), 1)


@bounded
async def test_api_lifespan_purges_at_startup_and_cancels_the_task(tmp_path: Path) -> None:
    """The real lifespan: purge task started with the API, purging right away, cancelled at
    shutdown."""
    from livekit_fakes import make_settings
    from voicelab.api.main import create_app
    from voicelab.core.migrations import run_migrations

    url = f"sqlite+aiosqlite:///{tmp_path / 'life.db'}"
    await asyncio.to_thread(run_migrations, url)
    engine = create_engine(url)
    factory = create_session_factory(engine)
    cid = new_id()
    async with factory() as s, s.begin():
        s.add(
            Call(
                id=cid,
                status="completed",
                channel="web",
                channel_user_id="u",
                room_name="r",
                ended_at=datetime.now(UTC) - timedelta(days=60),
            )
        )
        s.add(TranscriptTurn(call_id=cid, role="user", text=SECRET, at_ms=1))
    app = create_app(make_settings(database_url=url, app_env="test", transcript_retention_days=30))
    try:
        async with app.router.lifespan_context(app):
            task = app.state.purge_task
            left = -1
            for _ in range(200):
                async with factory() as s:
                    left = await s.scalar(select(func.count()).select_from(TranscriptTurn))
                if left == 0:
                    break
                await asyncio.sleep(0.05)
            assert left == 0
            assert not task.done()  # sleeping until the next run
        assert task.cancelled()
    finally:
        await engine.dispose()


@pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_URL"), reason="set TEST_POSTGRES_URL (postgresql+asyncpg://)"
)
@bounded
async def test_postgres_purge() -> None:
    url = os.environ["TEST_POSTGRES_URL"]
    engine = create_engine(url)
    factory = create_session_factory(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    old, new = new_id(), new_id()
    async with factory() as s, s.begin():
        for cid, ended in ((old, NOW - timedelta(days=40)), (new, NOW)):
            s.add(
                Call(
                    id=cid,
                    status="completed",
                    channel="web",
                    channel_user_id="u",
                    room_name="r",
                    ended_at=ended,
                )
            )
            s.add(TranscriptTurn(call_id=cid, role="user", text="x", at_ms=1))
            s.add(TranscriptTurn(call_id=cid, role="agent", text="y", at_ms=2))
    r1, r2 = await asyncio.gather(
        purge_transcripts(factory, 30, NOW, batch_size=1),
        purge_transcripts(factory, 30, NOW, batch_size=1),
    )
    assert r1 + r2 == 2
    async with factory() as s:
        assert await s.scalar(select(func.count()).select_from(TranscriptTurn)) == 2
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()
