"""TranscriptRecorder and TranscriptWriter (T-034): rows, caps, privacy, failure modes.

Offline: SQLite files in tmp dirs, the real AgentSession in text mode for real `ChatMessage`
shapes, synthetic events where the pipeline would need audio (STT/TTS metrics)."""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from livekit.agents import Agent, AgentSession, ConversationItemAddedEvent, llm
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from structlog.testing import capture_logs

from agent_fakes import ScriptedLLM, Step
from api_harness import ADMIN_KEY, Harness, auth
from livekit_fakes import make_settings
from test_agent_metadata import GOLDEN
from voicelab.agent import persist, worker
from voicelab.agent.metadata import parse_job_metadata
from voicelab.agent.observer import SessionObserver, TurnRecord
from voicelab.agent.persist import Row, TranscriptWriter
from voicelab.agent.recorder import (
    MAX_TURN_BYTES,
    TRUNCATION_MARKER,
    TranscriptRecorder,
    clean_text,
)
from voicelab.agent.worker import CallRunner
from voicelab.core.db import create_engine, create_session_factory
from voicelab.core.models import Base, Call, CallEvent, CallStatus, TranscriptTurn, new_id
from voicelab.core.services.call_metrics import summarize_latency

SECRET = "ZZ-DISTINCTIVE-TRANSCRIPT-7Q"
Factory = async_sessionmaker[AsyncSession]
T0 = 1_800_000_000.0


def bounded(fn: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> None:
        async with asyncio.timeout(60):
            await fn(*args, **kwargs)

    return wrapper


class Db:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.engine: AsyncEngine = create_engine(f"sqlite+aiosqlite:///{path}")
        self.factory: Factory = create_session_factory(self.engine)

    @property
    def url(self) -> str:
        return f"sqlite+aiosqlite:///{self.path}"

    async def create_schema(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def add_call(
        self,
        status: CallStatus = CallStatus.ACTIVE,
        ended_at: datetime | None = None,
        call_id: str | None = None,
    ) -> str:
        cid = call_id or new_id()
        async with self.factory() as s, s.begin():
            s.add(
                Call(
                    id=cid,
                    status=status.value,
                    channel="web",
                    channel_user_id="u",
                    room_name=f"call-{cid}",
                    ended_at=ended_at,
                )
            )
        return cid

    async def turns(self, call_id: str) -> list[TranscriptTurn]:
        async with self.factory() as s:
            return list(
                await s.scalars(
                    select(TranscriptTurn)
                    .where(TranscriptTurn.call_id == call_id)
                    .order_by(TranscriptTurn.at_ms, TranscriptTurn.id)
                )
            )

    async def events(self, call_id: str, type_: str = "turn.latency") -> list[dict[str, Any]]:
        async with self.factory() as s:
            rows = await s.scalars(
                select(CallEvent)
                .where(CallEvent.call_id == call_id, CallEvent.type == type_)
                .order_by(CallEvent.at, CallEvent.id)
            )
            return [dict(e.payload) for e in rows]


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Db]:
    d = Db(tmp_path / "agent.db")
    await d.create_schema()
    yield d
    await d.engine.dispose()


def make_recorder(db_: Db, **kw: Any) -> TranscriptRecorder:
    writer_kw = {k: kw.pop(k) for k in list(kw) if k in {"sleep", "monotonic", "retry_window_s"}}
    writer = TranscriptWriter(session_factory=db_.factory, **writer_kw)
    return TranscriptRecorder(writer, clock=lambda: T0, **kw)


def user(call_id: str, text_: str, at: float, **metrics: float) -> TurnRecord:
    return TurnRecord(call_id, "user", text_, at, metrics=metrics)


def agent(
    call_id: str, text_: str, at: float, interrupted: bool = False, **metrics: float
) -> TurnRecord:
    return TurnRecord(call_id, "agent", text_, at, interrupted=interrupted, metrics=metrics)


# --- rows and clock origin -------------------------------------------------------------------


@bounded
async def test_user_and_agent_turns_become_rows_with_latency_events(db: Db) -> None:
    cid = await db.add_call()
    rec = make_recorder(db)
    rec.on_started(cid, "fr")
    rec.on_human_joined(cid)  # origin: T0
    rec.on_turn(TurnRecord(cid, "agent", "Bonjour", T0 + 0.5, greeting=True))
    rec.on_turn(user(cid, "Salut", T0 + 3.0, transcription_delay=0.18, end_of_turn_delay=0.4))
    rec.on_turn(agent(cid, "Oui ?", T0 + 4.2, llm_node_ttft=0.42, tts_node_ttfb=0.15))
    await rec.aclose(5)

    turns = await db.turns(cid)
    assert [(t.role, t.text, t.at_ms) for t in turns] == [
        ("agent", "Bonjour", 500),
        ("user", "Salut", 3000),
        ("agent", "Oui ?", 4200),
    ]
    # the greeting has no latency event; the reply carries the user's STT delay
    assert await db.events(cid) == [
        {
            "turn": 1,
            "stt_ms": 180,
            "llm_first_token_ms": 420,
            "tts_first_byte_ms": 150,
            "interrupted": False,
        }
    ]


@bounded
async def test_missing_measures_are_none_and_interruptions_are_flagged(db: Db) -> None:
    cid = await db.add_call()
    rec = make_recorder(db)
    rec.on_human_joined(cid)
    rec.on_turn(user(cid, "a", T0 + 1))
    rec.on_turn(agent(cid, "b", T0 + 2, interrupted=True, llm_node_ttft=0.3))
    rec.on_turn(user(cid, "c", T0 + 5, transcription_delay=float("nan")))
    rec.on_turn(agent(cid, "d", T0 + 6, tts_node_ttfb=-1.0))
    await rec.aclose(5)
    events = await db.events(cid)
    assert events[0] == {
        "turn": 1,
        "stt_ms": None,
        "llm_first_token_ms": 300,
        "tts_first_byte_ms": None,
        "interrupted": True,
    }
    assert events[1]["stt_ms"] is None and events[1]["tts_first_byte_ms"] is None
    assert [e["turn"] for e in events] == [1, 2]
    summary = summarize_latency(events)
    assert summary.interrupted_count == 1 and summary.avg_llm_first_token_ms == 300.0


@bounded
async def test_a_user_turn_without_reply_gets_its_event_at_close(db: Db) -> None:
    cid = await db.add_call()
    rec = make_recorder(db)
    rec.on_human_joined(cid)
    rec.on_turn(user(cid, "allo ?", T0 + 1, transcription_delay=0.2))
    rec.on_closed(cid, "x")
    rec.on_closed(cid, "x")  # idempotent
    await rec.aclose(5)
    assert await db.events(cid) == [
        {
            "turn": 1,
            "stt_ms": 200,
            "llm_first_token_ms": None,
            "tts_first_byte_ms": None,
            "interrupted": False,
        }
    ]


@bounded
async def test_at_ms_is_relative_to_the_first_join_and_never_negative(db: Db) -> None:
    cid = await db.add_call()
    clock = iter([T0, T0 + 100])  # a reconnection must not move the origin
    rec = TranscriptRecorder(
        TranscriptWriter(session_factory=db.factory), clock=lambda: next(clock)
    )
    rec.on_human_joined(cid)
    rec.on_human_joined(cid)
    rec.on_turn(user(cid, "avant", T0 - 5))  # backdated before the join: clamped
    rec.on_turn(user(cid, "apres", T0 + 12.3456))
    await rec.aclose(5)
    assert [t.at_ms for t in await db.turns(cid)] == [0, 12346]


# --- real LiveKit shapes ---------------------------------------------------------------------


@bounded
async def test_real_agent_session_events_are_recorded(db: Db) -> None:
    cid = await db.add_call()
    rec = make_recorder(db)
    runner = make_runner(rec, cid)
    fake = ScriptedLLM([Step(text="Bonjour à vous."), Step(text="Très bien.")])
    async with AgentSession(llm=fake) as session:
        session.on("conversation_item_added", runner._on_item_added)
        await session.start(Agent(instructions="x"))
        rec.on_human_joined(cid)
        await session.run(user_input="Salut")
        await session.run(user_input="Ça va ?")
    await rec.aclose(5)
    turns = await db.turns(cid)
    assert [(t.role, t.text) for t in turns] == [
        ("user", "Salut"),
        ("agent", "Bonjour à vous."),
        ("user", "Ça va ?"),
        ("agent", "Très bien."),
    ]
    events = await db.events(cid)
    assert [e["turn"] for e in events] == [1, 2]
    # text mode: no STT and no TTS, but the LLM first token is measured by the framework
    assert all(e["stt_ms"] is None and e["tts_first_byte_ms"] is None for e in events)
    assert all(isinstance(e["llm_first_token_ms"], int) for e in events)
    assert all(e["interrupted"] is False for e in events)


def make_runner(observer: SessionObserver, call_id: str) -> CallRunner:
    import json

    data = json.loads(json.dumps(GOLDEN))
    data["call_id"] = call_id
    return CallRunner(
        SimpleNamespace(room=object()),  # type: ignore[arg-type]
        parse_job_metadata(json.dumps(data)),
        providers=SimpleNamespace(),  # type: ignore[arg-type]
        settings=make_settings(),
        vad=object(),
        observer=observer,
    )


@bounded
async def test_synthetic_chat_messages_with_full_metrics(db: Db) -> None:
    cid = await db.add_call()
    rec = make_recorder(db)
    runner = make_runner(rec, cid)
    rec.on_human_joined(cid)
    now = time.time()
    runner._on_item_added(
        ConversationItemAddedEvent(
            item=llm.ChatMessage(
                role="user",
                content=["Bonjour"],
                created_at=now + 1,
                metrics={"transcription_delay": 0.25, "end_of_turn_delay": 0.7},
            )
        )
    )
    runner._on_item_added(
        ConversationItemAddedEvent(
            item=llm.ChatMessage(
                role="assistant",
                content=["Bonjour !"],
                interrupted=True,
                created_at=now + 2,
                metrics={"llm_node_ttft": 0.5, "tts_node_ttfb": 0.12, "e2e_latency": 1.4},
            )
        )
    )
    await rec.aclose(5)
    assert await db.events(cid) == [
        {
            "turn": 1,
            "stt_ms": 250,
            "llm_first_token_ms": 500,
            "tts_first_byte_ms": 120,
            "interrupted": True,
        }
    ]
    assert [t.role for t in await db.turns(cid)] == ["user", "agent"]


class FakeHandle:
    def __init__(self, interrupted: bool = False) -> None:
        self.interrupted = interrupted
        self.callbacks: list[Callable[[Any], None]] = []

    def add_done_callback(self, cb: Callable[[Any], None]) -> None:
        self.callbacks.append(cb)

    def finish(self) -> None:
        for cb in self.callbacks:
            cb(self)


class FakeSession:
    handle = FakeHandle()

    def __init__(self, **_: Any) -> None:
        self.said: list[tuple[str, dict[str, Any]]] = []

    def on(self, *_: Any) -> None: ...

    async def start(self, *_: Any, **__: Any) -> None: ...

    def say(self, text_: str, **kw: Any) -> FakeHandle:
        self.said.append((text_, kw))
        return FakeSession.handle


@pytest.mark.parametrize(("interrupted"), [False, True])
@bounded
async def test_greeting_with_a_reason_is_recorded_explicitly(
    db: Db, monkeypatch: pytest.MonkeyPatch, interrupted: bool
) -> None:
    import json

    monkeypatch.setattr(worker, "Agent", lambda **kw: SimpleNamespace(**kw))
    monkeypatch.setattr(worker, "AgentSession", FakeSession)
    monkeypatch.setattr(worker, "multilingual_turn_detector_available", lambda: False)
    cid = await db.add_call()
    rec = make_recorder(db)
    data = json.loads(json.dumps(GOLDEN))
    data["call_id"] = cid
    data["reason"] = "confirmer la livraison"
    runner = CallRunner(
        SimpleNamespace(room=object()),  # type: ignore[arg-type]
        parse_job_metadata(json.dumps(data)),
        providers=SimpleNamespace(stt=1, llm=2, tts=3),  # type: ignore[arg-type]
        settings=make_settings(),
        vad=object(),
        observer=rec,
    )
    FakeSession.handle = FakeHandle(interrupted)
    rec.on_human_joined(cid)
    await runner._start_session()
    assert FakeSession.handle.callbacks  # recorded when the speech is done, not before
    FakeSession.handle.finish()
    await rec.aclose(5)
    turns = await db.turns(cid)
    assert len(turns) == 1 and turns[0].role == "agent"
    assert turns[0].text.startswith("Bonjour, j'appelle pour : confirmer la livraison")
    assert await db.events(cid) == []  # no metrics for the greeting


@bounded
async def test_greeting_without_a_reason_is_not_recorded_twice(
    db: Db, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    monkeypatch.setattr(worker, "Agent", lambda **kw: SimpleNamespace(**kw))
    monkeypatch.setattr(worker, "AgentSession", FakeSession)
    monkeypatch.setattr(worker, "multilingual_turn_detector_available", lambda: False)
    cid = await db.add_call()
    rec = make_recorder(db)
    data = json.loads(json.dumps(GOLDEN))
    data["call_id"] = cid
    data["reason"] = None
    runner = CallRunner(
        SimpleNamespace(room=object()),  # type: ignore[arg-type]
        parse_job_metadata(json.dumps(data)),
        providers=SimpleNamespace(stt=1, llm=2, tts=3),  # type: ignore[arg-type]
        settings=make_settings(),
        vad=object(),
        observer=rec,
    )
    FakeSession.handle = FakeHandle()
    await runner._start_session()
    assert FakeSession.handle.callbacks == []  # LiveKit reports it through conversation_item_added


# --- text hygiene and caps -------------------------------------------------------------------


def test_clean_text_strips_control_and_format_characters() -> None:
    dirty = "a\x00b\x1b[31mc‮evil​ d\r\ne\tf\x7f"
    assert clean_text(dirty) == "ab[31mcevil d  e f"
    assert clean_text("  \x00 ​ ") == ""
    assert clean_text("Été à 8 h, ça va ? 😀") == "Été à 8 h, ça va ? 😀"


def test_clean_text_truncates_at_a_character_boundary() -> None:
    out = clean_text("é" * 10_000)
    assert len(out.encode()) <= MAX_TURN_BYTES
    assert out.endswith(TRUNCATION_MARKER)
    out.encode("utf-8")  # valid
    assert clean_text("x" * 100, max_bytes=50).endswith(TRUNCATION_MARKER)


@bounded
async def test_call_caps_stop_the_recording_and_log_counts_only(db: Db) -> None:
    cid = await db.add_call()
    rec = make_recorder(db, max_call_turns=3)
    rec.on_human_joined(cid)
    with capture_logs() as logs:
        for i in range(6):
            rec.on_turn(user(cid, f"{SECRET} {i}", T0 + i))
        await rec.aclose(5)
    assert len(await db.turns(cid)) == 3
    assert any(e["event"] == "transcript.call_cap_reached" for e in logs)
    assert SECRET not in repr(logs)

    cid2 = await db.add_call()
    rec2 = make_recorder(db, max_call_bytes=100, max_turn_bytes=60)
    rec2.on_human_joined(cid2)
    for i in range(10):
        rec2.on_turn(user(cid2, "x" * 50, T0 + i))
    await rec2.aclose(5)
    assert len(await db.turns(cid2)) == 2


@bounded
async def test_empty_text_is_skipped(db: Db) -> None:
    cid = await db.add_call()
    rec = make_recorder(db)
    rec.on_turn(user(cid, " \x00 ", T0))
    await rec.aclose(5)
    assert await db.turns(cid) == []


# --- persistence failure modes ----------------------------------------------------------------


class FakeTime:
    """Virtual clock: `sleep` advances it, so retry windows run instantly."""

    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []
        self.on_sleep: Callable[[int], Awaitable[None]] | None = None

    def monotonic(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds
        if self.on_sleep is not None:
            await self.on_sleep(len(self.sleeps))
        await asyncio.sleep(0)


@bounded
async def test_missing_schema_is_retried_until_the_api_migrates(tmp_path: Path) -> None:
    d = Db(tmp_path / "late.db")  # no tables yet: the API has not migrated
    try:
        ft = FakeTime()

        async def migrate_after_two(n: int) -> None:
            if n == 2:
                await d.create_schema()
                await d.add_call(call_id="CALL1")

        ft.on_sleep = migrate_after_two
        rec = make_recorder(d, sleep=ft.sleep, monotonic=ft.monotonic)
        rec.on_human_joined("CALL1")
        rec.on_turn(user("CALL1", SECRET, T0 + 1))
        with capture_logs() as logs:
            await rec.aclose(30)
        assert [t.text for t in await d.turns("CALL1")] == [SECRET]
        assert rec.writer.stats.retries == 2 and rec.writer.stats.dropped == 0
        assert ft.sleeps[:2] == [0.5, 1.0]  # exponential backoff
        assert SECRET not in repr(logs)
    finally:
        await d.engine.dispose()


@bounded
async def test_gives_up_after_the_window_with_counters_and_no_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    d = Db(tmp_path / "never.db")  # schema never appears
    try:
        ft = FakeTime()
        rec = make_recorder(d, sleep=ft.sleep, monotonic=ft.monotonic, retry_window_s=20)
        rec.on_human_joined("CALL1")
        rec.on_turn(user("CALL1", SECRET, T0 + 1))
        rec.on_turn(agent("CALL1", SECRET, T0 + 2))
        caplog.set_level(logging.DEBUG)
        with capture_logs() as logs:
            await rec.aclose(30)
        stats = rec.writer.stats
        assert stats.written == 0 and stats.dropped_failed == 3  # 2 turns + 1 event
        assert sum(ft.sleeps) <= 20
        out = capsys.readouterr()
        everything = repr(logs) + caplog.text + out.out + out.err
        assert SECRET not in everything
        assert any(e["event"] == "transcript.batch_dropped" for e in logs)
    finally:
        await d.engine.dispose()


class BrokenFactory:
    """Session factory whose every session fails with an error that embeds the parameters,
    like SQLAlchemy messages do."""

    def __call__(self) -> Any:
        raise OperationalError("INSERT INTO transcript_turn", {"text": SECRET}, Exception(SECRET))


@bounded
async def test_unavailable_database_never_blocks_or_leaks(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    ft = FakeTime()
    writer = TranscriptWriter(
        session_factory=BrokenFactory(),  # type: ignore[arg-type]
        sleep=ft.sleep,
        monotonic=ft.monotonic,
        retry_window_s=5,
    )
    rec = TranscriptRecorder(writer, clock=lambda: T0)
    caplog.set_level(logging.DEBUG)
    with capture_logs() as logs:
        started = time.monotonic()
        for i in range(50):  # the audio loop side: instantaneous
            rec.on_turn(user("C", f"{SECRET} {i}", T0 + i))
        assert time.monotonic() - started < 1.0
        await rec.aclose(10)
    assert writer.stats.dropped_failed >= 50
    out = capsys.readouterr()
    assert SECRET not in repr(logs) + caplog.text + out.out + out.err


@bounded
async def test_flush_at_shutdown_is_bounded_when_the_database_hangs() -> None:
    class Hang:
        def __call__(self) -> Any:
            return self

        async def __aenter__(self) -> Any:
            await asyncio.sleep(3600)

        async def __aexit__(self, *_: Any) -> None: ...

    writer = TranscriptWriter(session_factory=Hang())  # type: ignore[arg-type]
    rec = TranscriptRecorder(writer, clock=lambda: T0)
    for i in range(5):
        rec.on_turn(user("C", f"t{i}", T0 + i))
    await asyncio.sleep(0.05)  # the writer holds the first batch
    started = time.monotonic()
    await rec.aclose(0.3)
    assert time.monotonic() - started < 3
    assert writer.stats.dropped_shutdown == 6  # 5 turns + the unanswered turn event
    assert writer.stats.written == 0
    rec.on_turn(user("C", "late", T0 + 9))  # after close: dropped and counted, no crash
    assert writer.stats.dropped_shutdown == 7


@bounded
async def test_a_full_queue_drops_and_counts(db: Db) -> None:
    writer = TranscriptWriter(session_factory=db.factory, queue_max=3)
    rec = TranscriptRecorder(writer, clock=lambda: T0)
    for i in range(10):
        rec.on_turn(user("C", f"t{i}", T0 + i))
    assert writer.stats.dropped_queue_full == 7
    await rec.aclose(2)


@bounded
async def test_redelivery_is_idempotent(db: Db) -> None:
    cid = await db.add_call()
    writer = TranscriptWriter(session_factory=db.factory)
    row = Row(
        "turn", cid, {"id": new_id(), "call_id": cid, "role": "user", "text": "x", "at_ms": 1}
    )
    event = Row(
        "event",
        cid,
        {
            "id": new_id(),
            "call_id": cid,
            "type": "turn.latency",
            "payload": {},
            "at": datetime.now(UTC),
        },
    )
    for _ in range(3):
        writer.submit(row)
        writer.submit(event)
    await writer.close(5)
    assert len(await db.turns(cid)) == 1
    assert len(await db.events(cid)) == 1


@bounded
async def test_rows_of_unknown_or_long_finished_calls_are_skipped(db: Db) -> None:
    now = datetime.now(UTC)
    recent = await db.add_call(CallStatus.COMPLETED, ended_at=now - timedelta(minutes=2))
    old = await db.add_call(CallStatus.COMPLETED, ended_at=now - timedelta(hours=3))
    active = await db.add_call(CallStatus.ACTIVE)
    rec = make_recorder(db)
    for cid in (recent, old, active, "nope"):
        rec.on_turn(user(cid, "x", T0))
    await rec.aclose(5)
    assert len(await db.turns(recent)) == 1  # a late flush of a call that just ended is normal
    assert len(await db.turns(active)) == 1
    assert await db.turns(old) == []
    stats = rec.writer.stats
    # each call got a turn row and the event of its unanswered user turn
    assert (stats.written, stats.dropped_call_ended, stats.dropped_no_call) == (4, 2, 2)
    async with db.factory() as s:  # the agent never changes the call state
        statuses = dict((await s.execute(select(Call.id, Call.status))).all())
    assert statuses[active] == "active" and statuses[recent] == "completed"


@bounded
async def test_two_writers_on_sqlite_wal(db: Db) -> None:
    """Agent and API write the same file at the same time (WAL, busy_timeout)."""
    cid = await db.add_call()
    other = Db(db.path)  # a second engine = a second connection pool, like the API process
    try:
        writer = TranscriptWriter(session_factory=db.factory)
        rec = TranscriptRecorder(writer, clock=lambda: T0)

        async def api_side() -> None:
            for i in range(30):
                async with other.factory() as s, s.begin():
                    s.add(CallEvent(call_id=cid, type="api.tick", payload={"i": i}))
                await asyncio.sleep(0)

        async def agent_side() -> None:
            for i in range(30):
                rec.on_turn(user(cid, f"t{i}", T0 + i))
                await asyncio.sleep(0)
            await rec.aclose(10)

        await asyncio.gather(api_side(), agent_side())
        assert len(await db.turns(cid)) == 30
        assert len(await db.events(cid, "api.tick")) == 30
        assert writer.stats.dropped == 0
        async with db.factory() as s:
            mode = (await s.execute(text("PRAGMA journal_mode"))).scalar_one()
            assert mode == "wal"
    finally:
        await other.engine.dispose()


@bounded
async def test_from_settings_uses_the_database_url(tmp_path: Path) -> None:
    d = Db(tmp_path / "s.db")
    await d.create_schema()
    cid = await d.add_call()
    await d.engine.dispose()
    rec = TranscriptRecorder.from_settings(make_settings(database_url=d.url))
    rec.on_turn(user(cid, "hello", T0))
    await rec.aclose(5)
    d2 = Db(tmp_path / "s.db")
    try:
        assert [t.text for t in await d2.turns(cid)] == ["hello"]
    finally:
        await d2.engine.dispose()


# --- round trip with the API ----------------------------------------------------------------


@bounded
async def test_round_trip_through_get_call(api: Harness, api_client: httpx.AsyncClient) -> None:
    response = await api_client.post(
        "/v1/calls", json={"channel": "web", "user_id": "U1"}, headers=auth()
    )
    assert response.status_code == 201, response.text
    cid = response.json()["id"]
    writer = TranscriptWriter(session_factory=api.factory)
    rec = TranscriptRecorder(writer, clock=lambda: T0)
    rec.on_human_joined(cid)
    rec.on_turn(TurnRecord(cid, "agent", "Bonjour", T0 + 0.4, greeting=True))
    rec.on_turn(user(cid, "Salut", T0 + 2, transcription_delay=0.2))
    rec.on_turn(agent(cid, "Oui", T0 + 3, llm_node_ttft=0.4, tts_node_ttfb=0.1))
    rec.on_turn(user(cid, "Stop", T0 + 5, transcription_delay=0.3))
    rec.on_turn(agent(cid, "Je disais", T0 + 6, interrupted=True, llm_node_ttft=0.6))
    await rec.aclose(5)

    body = (await api_client.get(f"/v1/calls/{cid}", headers=auth())).json()
    assert [(t["role"], t["text"], t["at_ms"]) for t in body["transcript"]] == [
        ("agent", "Bonjour", 400),
        ("user", "Salut", 2000),
        ("agent", "Oui", 3000),
        ("user", "Stop", 5000),
        ("agent", "Je disais", 6000),
    ]
    latency = body["latency"]
    assert latency["turn_count"] == 2 and latency["interrupted_count"] == 1
    assert latency["avg_stt_ms"] == 250.0
    assert latency["avg_llm_first_token_ms"] == 500.0
    assert latency["avg_tts_first_byte_ms"] == 100.0
    assert [t["interrupted"] for t in latency["turns"]] == [False, True]
    assert body["truncated"] is False

    # the manual deletion route still works on what the agent wrote
    deleted = await api_client.delete(f"/v1/calls/{cid}/transcript", headers=auth())
    assert deleted.status_code == 204
    body = (await api_client.get(f"/v1/calls/{cid}", headers=auth())).json()
    assert body["transcript"] == [] and body["latency"]["turn_count"] == 2
    assert ADMIN_KEY not in str(body)


def test_noop_and_recorder_satisfy_the_protocol(db: Db) -> None:
    assert isinstance(make_recorder(db), SessionObserver)


@pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_URL"), reason="set TEST_POSTGRES_URL (postgresql+asyncpg://)"
)
@bounded
async def test_postgres_round_trip() -> None:
    url = os.environ["TEST_POSTGRES_URL"]
    engine = create_engine(url)
    factory = create_session_factory(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    cid = new_id()
    async with factory() as s, s.begin():
        s.add(Call(id=cid, status="active", channel="web", channel_user_id="u", room_name="r"))
    rec = TranscriptRecorder(TranscriptWriter(database_url=url), clock=lambda: T0)
    rec.on_human_joined(cid)
    rec.on_turn(user(cid, "Salut", T0 + 1, transcription_delay=0.1))
    rec.on_turn(agent(cid, "Oui", T0 + 2, llm_node_ttft=0.2))
    rec.on_turn(agent(cid, "Oui", T0 + 2, llm_node_ttft=0.2))
    await rec.aclose(10)
    async with factory() as s:
        assert (await s.scalar(select(func.count()).select_from(TranscriptTurn))) == 3
        assert (await s.scalar(select(func.count()).select_from(CallEvent))) == 2
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


def test_writer_requires_a_target() -> None:
    with pytest.raises(ValueError):
        TranscriptWriter()
    assert persist.is_fatal(ValueError("x")) and not persist.is_fatal(TimeoutError())


# --- review fixes -----------------------------------------------------------------------------


@bounded
async def test_database_drivers_never_log_statements_at_debug(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """With the root logger at DEBUG (`make dev-agent`), aiosqlite logs full INSERT statements."""
    for name in worker.DB_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)
    worker.configure_agent_logging()
    caplog.set_level(logging.DEBUG)  # root
    ok = Db(tmp_path / "ok.db")
    await ok.create_schema()
    cid = await ok.add_call()
    rec = make_recorder(ok)
    rec.on_human_joined(cid)
    rec.on_turn(user(cid, f"{SECRET} ok", T0 + 1))
    await rec.aclose(5)
    assert [t.text for t in await ok.turns(cid)] == [f"{SECRET} ok"]
    await ok.engine.dispose()

    bad = Db(tmp_path / "bad.db")  # no schema: the insert path fails
    ft = FakeTime()
    rec2 = make_recorder(bad, sleep=ft.sleep, monotonic=ft.monotonic, retry_window_s=3)
    rec2.on_turn(user("C", f"{SECRET} bad", T0 + 1))
    await rec2.aclose(5)
    await bad.engine.dispose()
    assert caplog.records  # the capture works
    assert SECRET not in caplog.text
    assert all(SECRET not in r.getMessage() for r in caplog.records)


def test_ids_are_strictly_increasing_when_the_clock_steps_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ulid

    from voicelab.agent import recorder as rmod

    state = rmod._CallState()
    ids = []
    stamps = iter([1000.0, 1000.0, 1000.0, 500.0, 500.0, 2000.0])  # same ms, then back, then on
    real = ulid.ULID

    class Stepped:
        @staticmethod
        def from_int(v: int) -> Any:
            return real.from_int(v)

        @staticmethod
        def from_str(v: str) -> Any:
            return real.from_str(v)

        def __new__(cls) -> Any:  # type: ignore[misc]
            return real.from_timestamp(next(stamps))

    monkeypatch.setattr(rmod, "ULID", Stepped)
    started = time.monotonic()
    for _ in range(6):
        ids.append(TranscriptRecorder._next_id(state))
    assert time.monotonic() - started < 1  # no redraw loop
    assert ids == sorted(set(ids)) and len(ids) == 6


@bounded
async def test_integrity_errors_are_dropped_at_once_not_retried(db: Db) -> None:
    async with db.engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TRIGGER refuse BEFORE INSERT ON transcript_turn "
                "BEGIN SELECT RAISE(ABORT, 'refused'); END"
            )
        )
    cid = await db.add_call()
    ft = FakeTime()
    rec = make_recorder(db, sleep=ft.sleep, monotonic=ft.monotonic)
    rec.on_human_joined(cid)
    rec.on_turn(user(cid, SECRET, T0 + 1))
    await rec.aclose(5)
    stats = rec.writer.stats
    assert ft.sleeps == [] and stats.retries == 0  # no retry
    assert stats.dropped_failed >= 1 and stats.written == 0


@bounded
async def test_messages_without_llm_metrics_are_not_turns(db: Db) -> None:
    """The max-duration warning, the goodbye and a greeting without a reason carry no LLM
    metrics: transcript rows, but no `turn.latency` event and no turn number."""
    cid = await db.add_call()
    rec = make_recorder(db)
    rec.on_human_joined(cid)
    rec.on_turn(agent(cid, "Bonjour, ici Lea", T0 + 0.5))  # greeting through LiveKit
    rec.on_turn(user(cid, "Salut", T0 + 2, transcription_delay=0.2))
    rec.on_turn(agent(cid, "Il vous reste une minute", T0 + 2.5))  # announcement
    rec.on_turn(agent(cid, "Oui ?", T0 + 3, llm_node_ttft=0.4))
    rec.on_turn(agent(cid, "Au revoir", T0 + 9))
    await rec.aclose(5)
    assert len(await db.turns(cid)) == 5
    assert await db.events(cid) == [
        {
            "turn": 1,
            "stt_ms": 200,
            "llm_first_token_ms": 400,
            "tts_first_byte_ms": None,
            "interrupted": False,
        }
    ]
