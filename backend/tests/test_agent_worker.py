"""Worker glue with a fake JobContext: metadata rejection, provider errors, session end flow.

No LiveKit server, audio or network. The real AgentSession is covered in
test_agent_session_e2e.py; here `_start_session` is replaced where it would need a room.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from livekit import rtc
from structlog.testing import capture_logs

from agent_fakes import FakeClock
from livekit_fakes import make_settings
from test_agent_metadata import GOLDEN
from voicelab.agent import worker
from voicelab.agent.lifecycle import EndReason
from voicelab.agent.observer import NoopObserver, SessionObserver, TurnRecord
from voicelab.agent.worker import CallRunner, run_call
from voicelab.core.services.livekit import AGENT_NAME, user_identity


class FakeRoom:
    def __init__(self) -> None:
        self.handlers: dict[str, list[Any]] = {}
        self.remote_participants: dict[str, Any] = {}

    def on(self, event: str, cb: Any) -> None:
        self.handlers.setdefault(event, []).append(cb)

    def emit(self, event: str, *args: Any) -> None:
        for cb in self.handlers.get(event, []):
            cb(*args)


class FakeCtx:
    def __init__(self, metadata: str | None, call_id: str = "C1") -> None:
        self.job = SimpleNamespace(metadata=metadata, room=SimpleNamespace(name=f"call-{call_id}"))
        self.room = FakeRoom()
        self.shutdowns: list[str] = []
        self.deleted: list[str] = []
        self.connected = False
        self.shutdown_callbacks: list[Any] = []
        self.joined: asyncio.Future[Any] = asyncio.get_event_loop().create_future()
        self.delete_fails = False

    def shutdown(self, reason: str = "") -> None:
        self.shutdowns.append(reason)

    def delete_room(self, room_name: str | None = None) -> asyncio.Future[None]:
        fut: asyncio.Future[None] = asyncio.get_event_loop().create_future()
        if self.delete_fails:
            fut.set_exception(RuntimeError("boom"))
        else:
            self.deleted.append(room_name or "")
            fut.set_result(None)
        return fut

    async def connect(self, **_: Any) -> None:
        self.connected = True

    def add_shutdown_callback(self, cb: Any) -> None:
        self.shutdown_callbacks.append(cb)

    async def wait_for_participant(self, *, identity: str, kind: Any) -> Any:
        assert identity == user_identity(self.job.room.name.removeprefix("call-"))
        assert kind == rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD
        return await self.joined


def metadata(**overrides: Any) -> str:
    data = json.loads(json.dumps(GOLDEN))
    data["call_id"] = "C1"
    data.update(overrides)
    return json.dumps(data)


@pytest.fixture
def settings() -> Any:
    return make_settings()


def test_worker_registers_with_explicit_dispatch_name(settings: Any) -> None:
    server = worker.create_server(settings)
    assert AGENT_NAME == "voice-agent"
    assert server._agent_name == "voice-agent"  # explicit dispatch: never ""
    assert server._entrypoint_fnc is worker.entrypoint
    assert server.setup_fnc is worker.prewarm
    assert server._ws_url == "ws://livekit.test:7880"


# --- early failures end the job cleanly -------------------------------------------------------


@pytest.mark.parametrize("raw", [None, "", "not json", "{}", json.dumps({"version": 1})])
async def test_malformed_metadata_ends_the_job_without_raising(
    raw: str | None, settings: Any
) -> None:
    ctx = FakeCtx(raw)
    await run_call(ctx, settings=settings, vad=object())  # type: ignore[arg-type]
    assert ctx.shutdowns == ["invalid job metadata"]
    assert ctx.deleted == ["call-C1"]
    assert not ctx.connected


async def test_metadata_with_a_key_is_rejected_and_the_key_is_not_logged(settings: Any) -> None:
    secret = "-".join(["sk", "q" * 20])
    data = json.loads(metadata())
    data["providers"]["llm"]["api_key"] = secret
    ctx = FakeCtx(json.dumps(data))
    with capture_logs() as logs:
        await run_call(ctx, settings=settings, vad=object())  # type: ignore[arg-type]
    assert ctx.shutdowns == ["invalid job metadata"]
    assert [entry["event"] for entry in logs] == ["agent.job_rejected"]
    assert secret not in str(logs)


async def test_provider_build_error_ends_the_job_with_a_non_secret_log() -> None:
    ctx = FakeCtx(metadata())
    no_keys = make_settings(llm_api_key="", stt_api_key="", tts_api_key="")
    with capture_logs() as logs:
        await run_call(ctx, settings=no_keys, vad=object())  # type: ignore[arg-type]
    assert ctx.shutdowns == ["providers cannot be built"]
    assert not ctx.connected
    assert [entry["event"] for entry in logs] == ["agent.providers_invalid"]
    assert "LLM_API_KEY" in logs[0]["detail"]  # names the variable, never a value


async def test_delete_room_failure_still_ends_the_job(settings: Any) -> None:
    ctx = FakeCtx("not json")
    ctx.delete_fails = True
    await run_call(ctx, settings=settings, vad=object())  # type: ignore[arg-type]
    assert ctx.shutdowns == ["invalid job metadata"]


# --- session end flow --------------------------------------------------------------------------


def make_runner(
    settings: Any, observer: SessionObserver | None = None, **meta: Any
) -> tuple[CallRunner, FakeCtx, FakeClock, list[str]]:
    from voicelab.agent.metadata import parse_job_metadata

    ctx = FakeCtx(metadata(**meta))
    clock = FakeClock()
    parsed = parse_job_metadata(ctx.job.metadata)
    runner = CallRunner(
        ctx,  # type: ignore[arg-type]
        parsed,
        providers=SimpleNamespace(),  # type: ignore[arg-type]
        settings=settings,
        vad=object(),
        observer=observer,
        clock=clock,
    )
    started: list[str] = []

    async def fake_start() -> None:
        started.append("session")

    runner._start_session = fake_start  # type: ignore[method-assign]
    return runner, ctx, clock, started


def human(call_id: str = "C1") -> Any:
    return SimpleNamespace(identity=user_identity(call_id))


async def test_nobody_joins_the_agent_leaves_after_60s(settings: Any) -> None:
    runner, ctx, clock, started = make_runner(settings)
    task = asyncio.create_task(runner.run())
    await clock.advance(59)
    assert not ctx.shutdowns
    await clock.advance(2)
    await asyncio.wait_for(task, 1)
    assert started == []
    assert ctx.deleted == ["call-C1"]
    assert ctx.shutdowns == ["no_human_joined"]
    assert ctx.connected


async def test_human_joins_session_starts_then_left_for_10s_ends(settings: Any) -> None:
    runner, ctx, clock, started = make_runner(settings)
    task = asyncio.create_task(runner.run())
    await clock.advance(5)
    ctx.room.emit("participant_connected", human())
    ctx.joined.set_result(human())
    await clock.advance(1)
    assert started == ["session"]
    ctx.room.emit("participant_disconnected", human())
    await clock.advance(9)
    assert not ctx.shutdowns
    await clock.advance(2)
    await asyncio.wait_for(task, 1)
    assert ctx.shutdowns == ["human_left"]
    assert ctx.deleted == ["call-C1"]


async def test_events_of_other_identities_are_ignored(settings: Any) -> None:
    runner, ctx, clock, _ = make_runner(settings)
    task = asyncio.create_task(runner.run())
    await clock.advance(1)
    ctx.room.emit("participant_connected", SimpleNamespace(identity="user-OTHER"))
    await clock.advance(61)
    await asyncio.wait_for(task, 1)
    assert ctx.shutdowns == ["no_human_joined"]


async def test_human_already_in_the_room_when_the_agent_connects(settings: Any) -> None:
    runner, ctx, clock, started = make_runner(settings)
    ctx.room.remote_participants[user_identity("C1")] = human()
    ctx.joined.set_result(human())
    task = asyncio.create_task(runner.run())
    await clock.advance(70)  # the 60 s no-join timer was cancelled
    assert started == ["session"] and not ctx.shutdowns
    runner.lifecycle.request_end(EndReason.END_CALL)
    await asyncio.wait_for(task, 1)
    assert ctx.shutdowns == ["end_call"]


async def test_max_duration_warns_then_ends(settings: Any) -> None:
    runner, ctx, clock, _ = make_runner(settings)
    said: list[str] = []
    runner.session = SimpleNamespace(  # type: ignore[assignment]
        say=lambda text, **_: said.append(text),
        shutdown=lambda **_: runner._session_closed.set(),
    )
    ctx.room.remote_participants[user_identity("C1")] = human()
    ctx.joined.set_result(human())
    task = asyncio.create_task(runner.run())
    await clock.advance(539)
    assert said == []
    await clock.advance(2)
    assert len(said) == 1 and "environ 1 minute" in said[0]
    await clock.advance(60)
    await asyncio.wait_for(task, 1)
    assert ctx.shutdowns == ["max_duration"]
    assert ctx.deleted == ["call-C1"]


@pytest.mark.parametrize("needed", [True, False])
async def test_end_call_says_goodbye_only_when_needed(settings: Any, needed: bool) -> None:
    runner, ctx, clock, _ = make_runner(settings)
    said: list[str] = []
    shutdowns: list[dict[str, Any]] = []

    def say(text: str, **_: Any) -> None:
        said.append(text)

    def shutdown(**kw: Any) -> None:
        shutdowns.append(kw)
        runner._session_closed.set()

    runner.session = SimpleNamespace(say=say, shutdown=shutdown)  # type: ignore[assignment]
    runner._goodbye_needed = needed
    runner.lifecycle.start()
    runner.lifecycle.request_end(EndReason.END_CALL)
    await clock.advance(1)
    await asyncio.wait_for(runner.lifecycle.wait_ended(), 1)
    assert bool(said) is needed
    assert shutdowns == [{"drain": True}]
    assert ctx.shutdowns == ["end_call"]


async def test_session_closing_by_itself_ends_the_job(settings: Any) -> None:
    runner, ctx, clock, _ = make_runner(settings)
    runner.lifecycle.start()
    runner._on_close(SimpleNamespace(reason=SimpleNamespace(value="error"), error=ValueError("x")))
    await clock.advance(1)
    await asyncio.wait_for(runner.lifecycle.wait_ended(), 1)
    assert ctx.shutdowns == ["session_closed"]


async def test_a_crash_in_run_ends_the_job_cleanly(settings: Any) -> None:
    ctx = FakeCtx(metadata())

    async def boom(**_: Any) -> None:
        raise RuntimeError("connect failed")

    ctx.connect = boom  # type: ignore[method-assign]
    await run_call(ctx, settings=settings, vad=object())  # type: ignore[arg-type]
    assert ctx.shutdowns == ["call failed"]


# --- observer hooks ---------------------------------------------------------------------------


class Recording:
    def __init__(self) -> None:
        self.turns: list[TurnRecord] = []
        self.closed: list[str] = []
        self.joined: list[str] = []
        self.flushed: list[float] = []
        self.raise_always = False

    def on_started(self, call_id: str, language: str) -> None: ...

    def on_human_joined(self, call_id: str) -> None:
        self.joined.append(call_id)

    async def aclose(self, timeout_s: float) -> None:
        self.flushed.append(timeout_s)

    def on_turn(self, turn: TurnRecord) -> None:
        if self.raise_always:
            raise RuntimeError("db down")
        self.turns.append(turn)

    def on_usage(self, call_id: str, usage: Any) -> None: ...

    def on_closed(self, call_id: str, reason: str) -> None:
        self.closed.append(reason)


def test_noop_observer_satisfies_the_protocol() -> None:
    assert isinstance(NoopObserver(), SessionObserver)
    assert isinstance(Recording(), SessionObserver)


def item(role: str, text: str | None, **kw: Any) -> Any:
    from livekit.agents import ConversationItemAddedEvent, llm

    msg = llm.ChatMessage(role=role, content=[text] if text else [], **kw)  # type: ignore[arg-type]
    return ConversationItemAddedEvent(item=msg)


async def test_conversation_items_reach_the_observer(settings: Any) -> None:
    rec = Recording()
    runner, *_ = make_runner(settings, observer=rec)
    runner._on_item_added(item("user", "bonjour"))
    runner._on_item_added(
        item("assistant", "salut", interrupted=True, metrics={"llm_node_ttft": 0.2})
    )
    runner._on_item_added(item("system", "ignored"))
    runner._on_item_added(item("assistant", None))
    assert [(t.role, t.text, t.interrupted) for t in rec.turns] == [
        ("user", "bonjour", False),
        ("agent", "salut", True),
    ]
    assert rec.turns[1].metrics == {"llm_node_ttft": 0.2}
    assert all(t.call_id == "C1" for t in rec.turns)


async def test_a_failing_observer_never_breaks_the_call(settings: Any) -> None:
    rec = Recording()
    rec.raise_always = True
    runner, *_ = make_runner(settings, observer=rec)
    runner._on_item_added(item("user", "bonjour"))  # must not raise


async def test_observer_is_told_when_the_job_shuts_down(settings: Any) -> None:
    rec = Recording()
    runner, *_ = make_runner(settings, observer=rec)
    await runner._on_job_shutdown("done")
    assert rec.closed == ["done"]
    assert len(rec.flushed) == 1  # flushed, with a bound


async def test_a_hanging_flush_does_not_block_the_shutdown(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker, "FLUSH_TIMEOUT_S", 0.05)
    rec = Recording()

    async def hang(timeout_s: float) -> None:
        await asyncio.sleep(30)

    rec.aclose = hang  # type: ignore[method-assign]
    runner, *_ = make_runner(settings, observer=rec)
    async with asyncio.timeout(5):
        await runner._on_job_shutdown("done")


def test_turn_detection_vad_when_model_not_downloaded(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker, "multilingual_turn_detector_available", lambda: False)
    assert worker.choose_turn_detection(settings) is None
    assert worker.choose_turn_detection(make_settings(agent_turn_detector="vad")) is None


def test_turn_detection_multilingual_when_available(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import livekit.plugins.turn_detector.multilingual as mod

    sentinel = object()
    monkeypatch.setattr(worker, "multilingual_turn_detector_available", lambda: True)
    monkeypatch.setattr(mod, "MultilingualModel", lambda: sentinel)
    assert worker.choose_turn_detection(settings) is sentinel
    forced = make_settings(agent_turn_detector="multilingual")
    monkeypatch.setattr(worker, "multilingual_turn_detector_available", lambda: False)
    assert worker.choose_turn_detection(forced) is sentinel


def test_turn_detection_falls_back_to_vad_when_the_model_cannot_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The constructor fails when the model files are missing: no crash, VAD endpointing.

    The constructor is replaced (a real one loads ~100 MB of weights when `download-files`
    was run on the machine, which made this test slow and, once, apparently hang)."""
    import livekit.plugins.turn_detector.multilingual as mod

    def boom() -> Any:
        raise RuntimeError("Could not find file")

    monkeypatch.setattr(worker, "multilingual_turn_detector_available", lambda: True)
    monkeypatch.setattr(mod, "MultilingualModel", boom)
    with capture_logs() as logs:
        assert (
            worker.choose_turn_detection(make_settings(agent_turn_detector="multilingual")) is None
        )
    assert [e["event"] for e in logs] == ["agent.turn_detection_unavailable"]


def test_turn_detector_constants_match_the_plugin() -> None:
    from livekit.plugins.turn_detector.models import HG_MODEL, MODEL_REVISIONS, ONNX_FILENAME

    assert worker.TURN_DETECTOR_REPO == HG_MODEL
    assert MODEL_REVISIONS["multilingual"] == worker.TURN_DETECTOR_REVISION
    assert worker.TURN_DETECTOR_FILES[0] == f"onnx/{ONNX_FILENAME}"


def test_availability_check_is_false_without_downloaded_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    import huggingface_hub.constants as hub_constants

    monkeypatch.setattr(hub_constants, "HF_HUB_CACHE", str(tmp_path / "hub"))
    assert worker.multilingual_turn_detector_available() is False


def test_turn_handling_is_explicit_and_never_uses_the_cloud_defaults(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker, "multilingual_turn_detector_available", lambda: False)
    handling = worker.build_turn_handling(settings)
    assert handling["turn_detection"] == "vad"  # never absent (would build a cloud detector)
    assert handling["interruption"] == {"enabled": True, "mode": "vad"}


def test_livekit_pii_fields_are_never_logged_even_at_debug() -> None:
    import logging

    lg = logging.getLogger("livekit.agents")
    lg.setLevel(logging.DEBUG)  # what the CLI does with `--log-level debug`
    lg.filters.clear()
    worker.configure_agent_logging()  # must be enough on its own
    assert lg.level >= logging.INFO and worker._drop_pii in lg.filters
    lg.setLevel(logging.DEBUG)
    worker._silence_livekit_pii()  # job-process start re-applies it
    assert lg.level >= logging.INFO
    assert not lg.isEnabledFor(logging.DEBUG)
    record = logging.LogRecord("livekit.agents", logging.INFO, "f", 1, "msg", None, None)
    record.__dict__["lk.pii.user_transcript"] = "secret words"
    assert worker._drop_pii(record) is False
    plain = logging.LogRecord("livekit.agents", logging.INFO, "f", 1, "msg", None, None)
    assert worker._drop_pii(plain) is True
    assert worker._drop_pii in lg.filters
