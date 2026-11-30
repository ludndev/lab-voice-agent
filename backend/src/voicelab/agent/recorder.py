"""`TranscriptRecorder`: turns the session observer calls into `transcript_turn` and
`call_event` rows (T-034). See docs/transcripts.md.

Rows produced:

- one `transcript_turn` per committed message (role `user` or `agent`), plus the explicit
  greeting. `at_ms` is the number of milliseconds between the moment the agent saw the human join
  and the start of the message (`ChatMessage.created_at`, LiveKit's own epoch time). It is NOT
  exactly `Call.started_at` (set by the API from the webhook): the two clocks differ by the
  webhook delay and, with Postgres on another host, by the clock skew (normally well under 1 s).
- one `call_event` of type `turn.latency` per agent reply, with the payload read by
  `core.services.call_metrics`: `{"turn", "stt_ms", "llm_first_token_ms", "tts_first_byte_ms",
  "interrupted"}` (integer milliseconds, `None` when LiveKit did not measure it).

  * `stt_ms` = `transcription_delay` of the user message that this reply answers (time between
    the end of the user's speech and the final transcript);
  * `llm_first_token_ms` = `llm_node_ttft`, `tts_first_byte_ms` = `tts_node_ttfb` of the agent
    message; `interrupted` = the agent message was cut by the user.

Privacy: text is stored as is (it is the product) after removing control characters and capping
its size. It is never logged: this module logs counters and class names only.
"""

from __future__ import annotations

import math
import time
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog
from ulid import ULID

from voicelab.agent.observer import TurnRecord
from voicelab.agent.persist import Row, TranscriptWriter
from voicelab.core.config import Settings
from voicelab.core.services.call_metrics import TURN_LATENCY_EVENT

log = structlog.get_logger("voicelab.agent.recorder")

MAX_TURN_BYTES = 8 * 1024
MAX_CALL_TURNS = 1000
MAX_CALL_BYTES = 256 * 1024
TRUNCATION_MARKER = " [...]"
FLUSH_TIMEOUT_S = 5.0


def clean_text(text: str, max_bytes: int = MAX_TURN_BYTES) -> str:
    """Strip control and format characters (newlines and tabs become spaces), trim, and cap the
    UTF-8 size (cut at a character boundary, marker appended)."""
    out: list[str] = []
    for ch in text:
        cat = unicodedata.category(ch)
        if ch in "\n\r\t":
            out.append(" ")
        elif cat in ("Cc", "Cf", "Cs", "Co", "Cn"):
            continue  # control, format (bidi, zero width), surrogates, private use, unassigned
        else:
            out.append(ch)
    cleaned = "".join(out).strip()
    data = cleaned.encode("utf-8")
    if len(data) <= max_bytes:
        return cleaned
    keep = max_bytes - len(TRUNCATION_MARKER.encode())
    return data[:keep].decode("utf-8", errors="ignore").rstrip() + TRUNCATION_MARKER


def _ms(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return round(value * 1000)


@dataclass
class _CallState:
    origin: float | None = None  # epoch seconds of the human join seen by the agent
    turn_index: int = 0
    pending_user: bool = False
    pending_stt_ms: int | None = None
    turns: int = 0
    events: int = 0
    bytes: int = 0
    capped: bool = False
    skipped: int = 0
    last_id: str = ""
    closed: bool = False
    counts: dict[str, int] = field(default_factory=dict)


class TranscriptRecorder:
    """Implements `SessionObserver`. Methods are synchronous, cheap and never raise."""

    def __init__(
        self,
        writer: TranscriptWriter,
        *,
        clock: Callable[[], float] = time.time,
        max_turn_bytes: int = MAX_TURN_BYTES,
        max_call_turns: int = MAX_CALL_TURNS,
        max_call_bytes: int = MAX_CALL_BYTES,
    ) -> None:
        self.writer = writer
        self._clock = clock
        self._max_turn_bytes = max_turn_bytes
        self._max_turns = max_call_turns
        self._max_bytes = max_call_bytes
        self._calls: dict[str, _CallState] = {}

    @classmethod
    def from_settings(cls, settings: Settings) -> TranscriptRecorder:
        return cls(TranscriptWriter(database_url=settings.get_database_url()))

    # -- SessionObserver --

    def on_started(self, call_id: str, language: str) -> None:
        state = self._state(call_id)
        if state.origin is None:
            state.origin = self._clock()

    def on_human_joined(self, call_id: str) -> None:
        state = self._state(call_id)
        if state.origin is None:  # the first join only: reconnections do not move the origin
            state.origin = self._clock()

    def on_usage(self, call_id: str, usage: Any) -> None:
        return None

    def on_turn(self, turn: TurnRecord) -> None:
        state = self._state(turn.call_id)
        if state.capped:
            state.skipped += 1
            return
        text = clean_text(turn.text, self._max_turn_bytes)
        if not text:
            return
        size = len(text.encode("utf-8"))
        if state.turns >= self._max_turns or state.bytes + size > self._max_bytes:
            state.capped = True
            state.skipped += 1
            log.warning(
                "transcript.call_cap_reached", call_id=turn.call_id, turns=state.turns,
                size=state.bytes,
            )  # fmt: skip
            return
        if state.origin is None:
            state.origin = turn.created_at
        at_ms = max(0, round((turn.created_at - state.origin) * 1000))
        state.turns += 1
        state.bytes += size
        self.writer.submit(
            Row(
                "turn",
                turn.call_id,
                {
                    "id": self._next_id(state),
                    "call_id": turn.call_id,
                    "role": turn.role,
                    "text": text,
                    "at_ms": at_ms,
                },
            )
        )
        if turn.greeting:
            return
        if turn.role == "user":
            state.pending_user = True
            state.pending_stt_ms = _ms(turn.metrics.get("transcription_delay"))
        else:
            self._latency(state, turn.call_id, turn.created_at, turn.metrics, turn.interrupted)

    def on_closed(self, call_id: str, reason: str) -> None:
        state = self._state(call_id)
        if state.closed:
            return
        state.closed = True
        if state.pending_user:  # the user spoke and the agent never answered
            self._latency(state, call_id, self._clock(), {}, False)
        if state.skipped:
            log.warning("transcript.rows_skipped_by_cap", call_id=call_id, skipped=state.skipped)

    async def aclose(self, timeout_s: float = FLUSH_TIMEOUT_S) -> None:
        for call_id in list(self._calls):
            self.on_closed(call_id, "shutdown")
        try:
            stats = await self.writer.close(timeout_s)
        except Exception as exc:  # never break the shutdown
            log.warning("transcript.close_failed", error_type=type(exc).__name__)
            return
        log.info("transcript.flushed", **stats.as_log())
        if stats.dropped:
            log.warning("transcript.rows_dropped", dropped=stats.dropped)

    # -- internals --

    def _state(self, call_id: str) -> _CallState:
        state = self._calls.get(call_id)
        if state is None:
            state = self._calls[call_id] = _CallState()
        return state

    @staticmethod
    def _next_id(state: _CallState) -> str:
        """ULIDs that increase within a call even inside one millisecond (stable ordering)."""
        new = str(ULID())
        while new <= state.last_id:  # same millisecond: draw again (a few draws at most)
            new = str(ULID())
        state.last_id = new
        return new

    def _latency(
        self,
        state: _CallState,
        call_id: str,
        created_at: float,
        metrics: Mapping[str, Any],
        interrupted: bool,
    ) -> None:
        if state.events >= self._max_turns:
            return
        state.turn_index += 1
        state.events += 1
        payload = {
            "turn": state.turn_index,
            "stt_ms": state.pending_stt_ms,
            "llm_first_token_ms": _ms(metrics.get("llm_node_ttft")),
            "tts_first_byte_ms": _ms(metrics.get("tts_node_ttfb")),
            "interrupted": bool(interrupted),
        }
        state.pending_user = False
        state.pending_stt_ms = None
        self.writer.submit(
            Row(
                "event",
                call_id,
                {
                    "id": self._next_id(state),
                    "call_id": call_id,
                    "type": TURN_LATENCY_EVENT,
                    "payload": payload,
                    "at": datetime.fromtimestamp(created_at, UTC),
                },
            )
        )
