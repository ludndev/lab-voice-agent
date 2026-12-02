"""Where transcript and latency persistence (T-034) plugs into the worker.

The worker calls the methods of a `SessionObserver`; the default `NoopObserver` ignores
everything. `recorder.TranscriptRecorder` is the implementation that writes `transcript_turn` and
`call_event` rows; `entrypoint` passes it to `run_call(..., observer=...)`.

Events of the installed livekit-agents 1.9.0 behind each method (docs/agent-worker.md):

- `on_turn`: session event `conversation_item_added` (`ConversationItemAddedEvent.item`, a
  `ChatMessage`). The user message arrives once the turn is committed, the assistant one when
  its speech finishes or is interrupted (`interrupted=True`). Per-turn latencies are in
  `ChatMessage.metrics` (`MetricsReport`: `transcription_delay`, `end_of_turn_delay`,
  `llm_node_ttft`, `tts_node_ttfb`, `playback_latency`... only the keys the pipeline measured).
  The session event `metrics_collected` is deprecated in 1.9.0 and is not used.
- `on_usage`: session event `session_usage_updated` (cumulative per-model usage).
- `on_closed`: session event `close`.

The greeting spoken with a reason is said with `add_to_chat_ctx=False`: it never fires
`conversation_item_added`, so the worker reports it itself through `on_turn` (`greeting=True`).

Observer methods are called on the event loop from LiveKit callbacks: they must return quickly
(schedule a task for any I/O) and must not raise (the worker swallows and logs exceptions).
They receive the transcript text: a persistence implementation must store it, never log it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable


@dataclass(frozen=True)
class TurnRecord:
    """One committed conversation turn."""

    call_id: str
    role: Literal["user", "agent"]
    text: str
    created_at: float  # epoch seconds (LiveKit event time)
    interrupted: bool = False
    metrics: Mapping[str, Any] = field(default_factory=dict)
    greeting: bool = False  # the explicit greeting turn (no metrics, no latency event)


@runtime_checkable
class SessionObserver(Protocol):
    def on_started(self, call_id: str, language: str) -> None: ...

    def on_human_joined(self, call_id: str) -> None: ...

    def on_turn(self, turn: TurnRecord) -> None: ...

    def on_usage(self, call_id: str, usage: Any) -> None: ...

    def on_closed(self, call_id: str, reason: str) -> None: ...

    async def aclose(self, timeout_s: float) -> None:
        """Flush what is pending, within `timeout_s`. Never raises."""
        ...


class NoopObserver:
    """Default observer: does nothing."""

    def on_started(self, call_id: str, language: str) -> None:
        return None

    def on_human_joined(self, call_id: str) -> None:
        return None

    def on_turn(self, turn: TurnRecord) -> None:
        return None

    def on_usage(self, call_id: str, usage: Any) -> None:
        return None

    def on_closed(self, call_id: str, reason: str) -> None:
        return None

    async def aclose(self, timeout_s: float) -> None:
        return None
