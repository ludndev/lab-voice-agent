"""LiveKit agent worker: `python -m voicelab.agent.worker dev|start|download-files`.

One job = one call. The API dispatches the agent `voice-agent` explicitly (never automatically)
with JSON metadata; `entrypoint` validates it, builds the providers from the worker environment,
waits for the human, runs an `AgentSession` (VAD, STT, LLM, TTS) and leaves when the lifecycle
says so (`lifecycle.py`).

The agent never changes the call state: the API finalises the call from the LiveKit webhooks.
The only thing it writes to the database is the transcript and the per-turn latencies
(T-034: `observer.py` hooks, `recorder.py` and `persist.py` implementation).

Every LiveKit API used here was checked against the installed livekit-agents 1.9.0
(docs/agent-worker.md).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import time
import warnings
from typing import Any

import structlog
from livekit import rtc
from livekit.agents import (
    Agent,
    AgentServer,
    AgentSession,
    AutoSubscribe,
    ConversationItemAddedEvent,
    JobContext,
    JobProcess,
    SessionUsageUpdatedEvent,
    cli,
    llm,
    room_io,
)
from livekit.plugins import silero

from voicelab.agent.lifecycle import (
    Clock,
    EndReason,
    LifecycleConfig,
    SessionLifecycle,
)
from voicelab.agent.metadata import JobMetadata, MetadataError, parse_job_metadata
from voicelab.agent.observer import NoopObserver, SessionObserver, TurnRecord
from voicelab.agent.prompt import (
    build_context_message,
    build_greeting,
    build_greeting_note,
    build_instructions,
    goodbye,
    max_duration_warning,
)
from voicelab.agent.recorder import FLUSH_TIMEOUT_S, TranscriptRecorder
from voicelab.agent.tools import ToolDeps, build_tools
from voicelab.core.config import Settings, SettingsError, get_settings
from voicelab.core.logs import bind_call_id, redact_processor
from voicelab.core.providers.factory import (
    LiveKitProviders,
    ProviderBuildError,
    build_livekit_providers,
)
from voicelab.core.services.livekit import AGENT_NAME, user_identity

log = structlog.get_logger("voicelab.agent.worker")

SESSION_CLOSE_WAIT_S = 10.0
DELETE_ROOM_WAIT_S = 5.0


# --- logging --------------------------------------------------------------------------------


def configure_agent_logging() -> None:
    """structlog events become plain stdlib records (message + `extra` fields).

    The LiveKit worker owns the logging pipeline: job processes ship their records to the main
    process through a queue and its handlers format them (JSON or colours, `--log-level`).
    `core.logs.configure_logging` (own handler, pre-rendered JSON) cannot be used here: its
    records break that queue. Same conventions otherwise: `call_id` from contextvars on every
    line, keys and transcript text redacted by `core.logs.redact_processor`.
    """
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            redact_processor,
            structlog.stdlib.render_to_log_kwargs,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
    logging.getLogger("voicelab").setLevel(logging.DEBUG)
    _silence_livekit_pii()
    _silence_db_drivers()


def _drop_pii(record: logging.LogRecord) -> bool:
    """LiveKit marks transcript and prompt text as `lk.pii.*` record fields: never emit them."""
    return not any(key.startswith("lk.pii") for key in record.__dict__)


# These loggers print full SQL statements with their parameters (the transcript text) at DEBUG
# (`aiosqlite`: every statement; `sqlalchemy.engine`: statements and parameters; `asyncpg`).
DB_LOGGERS = ("aiosqlite", "sqlalchemy.engine", "sqlalchemy.pool", "asyncpg")


def _silence_db_drivers() -> None:
    """Keep the database drivers at WARNING or above whatever the root level or `--log-level`
    says: at DEBUG they log INSERT statements with the transcript text."""
    for name in DB_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def _silence_livekit_pii() -> None:
    """`livekit.agents` logs `lk.pii.text` / `lk.pii.user_transcript` (transcript, reason) at
    DEBUG, the `make dev-agent` default. Keep its loggers and the plugins' at INFO or above
    whatever `--log-level` says, and drop any record carrying a `lk.pii.*` field."""
    from livekit.agents import Plugin

    loggers = [logging.getLogger("livekit"), logging.getLogger("livekit.agents")]
    loggers += [p.logger for p in Plugin.registered_plugins if p.logger is not None]
    for lg in loggers:
        if lg.level == logging.NOTSET or lg.level < logging.INFO:
            lg.setLevel(logging.INFO)
        if _drop_pii not in lg.filters:
            lg.addFilter(_drop_pii)


# --- turn detection -------------------------------------------------------------------------


# Copied from `livekit.plugins.turn_detector.models` (checked by a test): importing that package
# registers an inference runner in the worker, which must only happen when the model is wanted.
TURN_DETECTOR_REPO = "livekit/turn-detector"
TURN_DETECTOR_REVISION = "v0.4.1-intl"
TURN_DETECTOR_FILES = ("onnx/model_q8.onnx", "languages.json")


def multilingual_turn_detector_available() -> bool:
    """True when the model files of the multilingual turn detector are in the local cache.

    No network access and no plugin import: `download-files` is what fetches the files
    (docs/agent-worker.md)."""
    try:
        from huggingface_hub import try_to_load_from_cache

        return all(
            isinstance(
                try_to_load_from_cache(TURN_DETECTOR_REPO, name, revision=TURN_DETECTOR_REVISION),
                str,
            )
            for name in TURN_DETECTOR_FILES
        )
    except Exception:  # hub missing or cache unreadable: treat as unavailable
        return False


def choose_turn_detection(settings: Settings) -> Any | None:
    """The turn detector object to pass to `AgentSession`, or None for VAD endpointing.

    `auto` uses the multilingual model only when it is already downloaded. `multilingual`
    forces the attempt; if the model cannot be built (files missing), both log an error and fall
    back to VAD endpointing so that the call still works."""
    mode = settings.agent_turn_detector
    if mode == "vad":
        return None
    if mode == "auto" and not multilingual_turn_detector_available():
        log.info("agent.turn_detection", mode="vad", reason="model_not_downloaded")
        return None
    with warnings.catch_warnings():  # the plugin is deprecated in 1.9.0 (see the docs)
        warnings.simplefilter("ignore", DeprecationWarning)
        from livekit.plugins.turn_detector.multilingual import MultilingualModel

    try:
        detector = MultilingualModel()
    except Exception as exc:  # files missing or unreadable: a call is better than no call
        log.error("agent.turn_detection_unavailable", error_type=type(exc).__name__)
        return None
    log.info("agent.turn_detection", mode="multilingual")
    return detector


def build_turn_handling(settings: Settings) -> dict[str, Any]:
    """`AgentSession(turn_handling=...)`: interruptions on, plain VAD interruption detection,
    and an explicit turn detector.

    - `interruption.mode="vad"`: the default adaptive mode calls the LiveKit Cloud inference
      gateway with the LiveKit key, never wanted here.
    - `turn_detection` is always given: when absent, AgentSession builds
      `inference.TurnDetector()`, which in dev mode sends a token signed with the LiveKit API
      key to that same gateway (seen in the smoke test: a 401 from the cloud).
    """
    detector = choose_turn_detection(settings)
    return {
        "interruption": {"enabled": True, "mode": "vad"},
        "turn_detection": detector if detector is not None else "vad",
    }


# --- one call -------------------------------------------------------------------------------


class CallRunner:
    """State and wiring of one call. `ctx` is the LiveKit JobContext."""

    def __init__(
        self,
        ctx: JobContext,
        meta: JobMetadata,
        providers: LiveKitProviders,
        *,
        settings: Settings,
        vad: Any,
        observer: SessionObserver | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.ctx = ctx
        self.meta = meta
        self.providers = providers
        self.settings = settings
        self.vad = vad
        self.observer: SessionObserver = observer or NoopObserver()
        self.identity = user_identity(meta.call_id)
        self.session: AgentSession | None = None
        self._goodbye_needed = False
        self._session_closed = asyncio.Event()
        self.lifecycle = SessionLifecycle(
            LifecycleConfig(max_duration_s=meta.agent.max_duration_s),
            on_warning=self._warn,
            on_end=self._finish,
            clock=clock,
        )

    # -- main flow --

    async def run(self) -> None:
        ctx = self.ctx
        await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)
        ctx.add_shutdown_callback(self._on_job_shutdown)
        ctx.room.on("participant_connected", self._on_participant_connected)
        ctx.room.on("participant_disconnected", self._on_participant_disconnected)
        ctx.room.on("disconnected", self._on_room_disconnected)
        self.lifecycle.start()
        log.info("agent.joined_room", language=self.meta.language)
        if self.identity in ctx.room.remote_participants:
            self._human_joined()

        join = asyncio.create_task(
            ctx.wait_for_participant(
                identity=self.identity, kind=rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD
            )
        )
        ended = asyncio.create_task(self.lifecycle.wait_ended())
        try:
            await asyncio.wait({join, ended}, return_when=asyncio.FIRST_COMPLETED)
            if join.done() and not join.cancelled() and join.exception() is None:
                if not self.lifecycle.is_ending:
                    await self._start_session()
            else:
                join.cancel()
        finally:
            for t in (join, ended):
                if not t.done():
                    t.cancel()
            await asyncio.gather(join, ended, return_exceptions=True)
        await self.lifecycle.wait_ended()

    async def _start_session(self) -> None:
        meta = self.meta
        language = meta.language

        async def end_call(goodbye_needed: bool) -> bool:
            self._goodbye_needed = goodbye_needed
            return self.lifecycle.request_end(EndReason.END_CALL)

        tools = build_tools(meta.agent.tools, ToolDeps(language=language, end_call=end_call))
        chat_ctx = llm.ChatContext.empty()
        context_message = build_context_message(meta.reason, language)
        if context_message is not None:
            chat_ctx.add_message(role="user", content=context_message)
            # The spoken greeting contains the reason, so it is NOT added to the chat history
            # (user text would otherwise appear as the model's own words, outside the
            # delimiters). A fixed assistant line without the reason stands in for it.
            chat_ctx.add_message(role="assistant", content=build_greeting_note(language))

        agent = Agent(
            instructions=build_instructions(meta.agent.system_prompt, language),
            chat_ctx=chat_ctx,
            tools=tools,
        )
        session: AgentSession = AgentSession(
            stt=self.providers.stt,
            llm=self.providers.llm,
            tts=self.providers.tts,
            vad=self.vad,
            turn_handling=build_turn_handling(self.settings),  # type: ignore[arg-type]
            user_away_timeout=None,
        )
        self.session = session
        session.on("conversation_item_added", self._on_item_added)
        session.on("session_usage_updated", self._on_usage)
        session.on("close", self._on_close)

        await session.start(
            agent,
            room=self.ctx.room,
            room_options=room_io.RoomOptions(
                participant_identity=self.identity,
                participant_kinds=[rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD],
                text_input=False,
                # The lifecycle owns the "human left" rule (10 s grace, reconnection allowed).
                close_on_disconnect=False,
                delete_room_on_close=False,
            ),
            record=False,
        )
        self._safe(self.observer.on_started, self.meta.call_id, language)
        greeting = build_greeting(meta.agent.greeting, meta.reason, language)
        started_at = time.time()
        handle = session.say(
            greeting,
            allow_interruptions=True,
            add_to_chat_ctx=context_message is None,
        )
        if context_message is not None and hasattr(handle, "add_done_callback"):
            # Said with add_to_chat_ctx=False: no `conversation_item_added`, so record it here.
            handle.add_done_callback(
                lambda h: self._record_greeting(greeting, started_at, bool(h.interrupted))
            )
        log.info("agent.session_started", tools=len(tools))

    # -- lifecycle callbacks --

    async def _warn(self, seconds_left: int) -> None:
        if self.session is None or self.lifecycle.is_ending:
            return
        self.session.say(
            max_duration_warning(seconds_left, self.meta.language), allow_interruptions=False
        )
        log.info("agent.max_duration_warning", seconds_left=seconds_left)

    async def _finish(self, reason: EndReason) -> None:
        """End of the call: close the session, remove the room, end the job. Never raises."""
        session = self.session
        try:
            if session is not None and not self._session_closed.is_set():
                if reason is EndReason.END_CALL and self._goodbye_needed:
                    with contextlib.suppress(Exception):
                        session.say(goodbye(self.meta.language), allow_interruptions=False)
                with contextlib.suppress(Exception):
                    session.shutdown(drain=True)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._session_closed.wait(), SESSION_CLOSE_WAIT_S)
        finally:
            await self._leave_room(reason.value)

    async def _leave_room(self, why: str) -> None:
        """Delete the room (this disconnects the human and the agent; LiveKit then sends the
        webhooks the API uses to finalise the call) and end the job."""
        ctx = self.ctx
        try:
            fut = ctx.delete_room(room_name=ctx.job.room.name)
            await asyncio.wait_for(asyncio.ensure_future(fut), DELETE_ROOM_WAIT_S)
        except Exception as exc:
            log.warning("agent.delete_room_failed", error_type=type(exc).__name__)
        log.info("agent.call_ended", reason=why)
        ctx.shutdown(why)

    def _record_greeting(self, text: str, started_at: float, interrupted: bool) -> None:
        self._safe(
            self.observer.on_turn,
            TurnRecord(
                call_id=self.meta.call_id,
                role="agent",
                text=text,
                created_at=started_at,
                interrupted=interrupted,
                greeting=True,
            ),
        )

    async def _on_job_shutdown(self, reason: str) -> None:
        self.lifecycle.stop()
        self._safe(self.observer.on_closed, self.meta.call_id, reason or "job_shutdown")
        # The room is already deleted: flush the transcript before the process goes away,
        # bounded (LiveKit force-kills a job that overstays its shutdown timeout).
        try:
            await asyncio.wait_for(self.observer.aclose(FLUSH_TIMEOUT_S), FLUSH_TIMEOUT_S + 2)
        except Exception as exc:
            log.warning("agent.observer_flush_failed", error_type=type(exc).__name__)

    # -- room events (sync callbacks, called by the rtc SDK) --

    def _on_participant_connected(self, participant: rtc.RemoteParticipant) -> None:
        if participant.identity == self.identity:
            log.info("agent.human_joined")
            self._human_joined()

    def _human_joined(self) -> None:
        self._safe(self.observer.on_human_joined, self.meta.call_id)
        self.lifecycle.human_joined()

    def _on_participant_disconnected(self, participant: rtc.RemoteParticipant) -> None:
        if participant.identity == self.identity:
            log.info("agent.human_left")
            self.lifecycle.human_left()

    def _on_room_disconnected(self, *_: Any) -> None:
        log.warning("agent.room_disconnected")
        self.lifecycle.request_end(EndReason.SESSION_CLOSED)

    # -- session events --

    def _on_item_added(self, event: ConversationItemAddedEvent) -> None:
        item = event.item
        if not isinstance(item, llm.ChatMessage) or item.role not in ("user", "assistant"):
            return
        text = (item.text_content or "").strip()
        if not text:
            return
        self._safe(
            self.observer.on_turn,
            TurnRecord(
                call_id=self.meta.call_id,
                role="user" if item.role == "user" else "agent",
                text=text,
                created_at=item.created_at,
                interrupted=item.interrupted,
                metrics=dict(item.metrics),
            ),
        )

    def _on_usage(self, event: SessionUsageUpdatedEvent) -> None:
        self._safe(self.observer.on_usage, self.meta.call_id, event.usage)

    def _on_close(self, event: Any) -> None:
        self._session_closed.set()
        reason = str(getattr(getattr(event, "reason", None), "value", "closed"))
        error = getattr(event, "error", None)
        log.info(
            "agent.session_closed",
            reason=reason,
            error_type=type(error).__name__ if error is not None else None,
        )
        self.lifecycle.request_end(EndReason.SESSION_CLOSED)

    @staticmethod
    def _safe(fn: Any, *args: Any) -> None:
        try:
            fn(*args)
        except Exception as exc:  # an observer must never break the call
            log.warning("agent.observer_failed", error_type=type(exc).__name__)


# --- job entry ------------------------------------------------------------------------------


async def _reject(ctx: JobContext, why: str) -> None:
    """End a job that cannot serve the call: remove the room so the caller is not left alone
    in a room without an agent, then end the job. Never raises."""
    try:
        fut = ctx.delete_room(room_name=ctx.job.room.name)
        await asyncio.wait_for(asyncio.ensure_future(fut), DELETE_ROOM_WAIT_S)
    except Exception as exc:
        log.warning("agent.delete_room_failed", error_type=type(exc).__name__)
    ctx.shutdown(why)


async def run_call(
    ctx: JobContext,
    *,
    settings: Settings,
    vad: Any,
    observer: SessionObserver | None = None,
    clock: Clock | None = None,
) -> None:
    """Whole life of one job. Malformed metadata or providers that cannot be built end the job
    cleanly (a non-secret log line, no exception, so no restart loop)."""
    try:
        meta = parse_job_metadata(ctx.job.metadata)
    except MetadataError as exc:
        log.error("agent.job_rejected", detail=str(exc))
        await _reject(ctx, "invalid job metadata")
        return
    bind_call_id(meta.call_id)
    try:
        providers = build_livekit_providers(
            meta.providers,
            settings,
            meta.language,
            llm_read_timeout_s=settings.agent_llm_read_timeout_s,
        )
    except ProviderBuildError as exc:  # the message names fields and variables, never values
        log.error("agent.providers_invalid", detail=str(exc))
        await _reject(ctx, "providers cannot be built")
        return
    runner = CallRunner(
        ctx, meta, providers, settings=settings, vad=vad, observer=observer, clock=clock
    )
    try:
        await runner.run()
    except Exception as exc:
        log.error("agent.call_failed", error_type=type(exc).__name__)
        runner.lifecycle.request_end(EndReason.SESSION_CLOSED)
        await _reject(ctx, "call failed")


def prewarm(proc: JobProcess) -> None:
    """Once per job process, before any job: load the Silero VAD (bundled ONNX file)."""
    proc.userdata["vad"] = silero.VAD.load()


async def entrypoint(ctx: JobContext) -> None:
    try:
        settings = get_settings()
    except SettingsError:
        # The message lists field names only, but the process cannot do anything without it.
        structlog.get_logger("voicelab.agent.worker").error("agent.settings_invalid")
        ctx.shutdown("invalid settings")
        return
    configure_agent_logging()
    vad = ctx.proc.userdata.get("vad")
    if vad is None:  # prewarm did not run (tests, console): load it now
        vad = silero.VAD.load()
    await run_call(
        ctx, settings=settings, vad=vad, observer=TranscriptRecorder.from_settings(settings)
    )


# --- process entry --------------------------------------------------------------------------


def create_server(settings: Settings) -> AgentServer:
    """The worker: explicit dispatch only (`agent_name`), LiveKit credentials from Settings."""
    server = AgentServer(
        ws_url=settings.livekit_url,
        api_key=settings.livekit_api_key,
        api_secret=settings.livekit_api_secret.get_secret_value(),
        setup_fnc=prewarm,
    )
    server.rtc_session(entrypoint, agent_name=AGENT_NAME)
    return server


def _register_plugins(settings: Settings) -> None:
    """Import the turn detector plugin in the MAIN process: importing it registers its
    inference runner, which the worker starts. `download-files` needs it imported too."""
    mode = settings.agent_turn_detector
    wanted = (
        "download-files" in sys.argv
        or mode == "multilingual"
        or (mode == "auto" and multilingual_turn_detector_available())
    )
    if wanted:
        import livekit.plugins.turn_detector  # noqa: F401


def run() -> None:
    """Console entry point (`voicelab-agent <dev|start|download-files>`)."""
    try:
        settings = get_settings()
    except SettingsError as exc:
        print(f"invalid settings: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    configure_agent_logging()
    # The framework would preload local VAD and end-of-turn weights (about 450 MB) that this
    # worker does not use (Silero comes from our own prewarm, turn detection is explicit).
    os.environ.setdefault("LIVEKIT_AGENTS_PRELOAD_LOCAL_INFERENCE", "0")
    _register_plugins(settings)
    cli.run_app(create_server(settings))


if __name__ == "__main__":
    run()
