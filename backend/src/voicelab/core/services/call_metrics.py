"""Latency metrics of a call, derived from `CallEvent` rows of type `turn.latency`.

Payload written by the agent (T-034), one event per conversation turn:

    {"turn": 3, "stt_ms": 180, "llm_first_token_ms": 420, "tts_first_byte_ms": 150,
     "interrupted": false}

Every field is optional and parsed defensively: a payload that is not an object, a negative or
non-numeric measure, or an unknown field is ignored. No FastAPI here.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

TURN_LATENCY_EVENT = "turn.latency"
_FIELDS = ("stt_ms", "llm_first_token_ms", "tts_first_byte_ms")


@dataclass(frozen=True)
class TurnLatency:
    turn: int
    stt_ms: float | None
    llm_first_token_ms: float | None
    tts_first_byte_ms: float | None
    interrupted: bool


@dataclass(frozen=True)
class LatencySummary:
    turns: list[TurnLatency]
    interrupted_count: int
    avg_stt_ms: float | None
    avg_llm_first_token_ms: float | None
    avg_tts_first_byte_ms: float | None


def _measure(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if value != value or value < 0 or value == float("inf"):  # NaN, negative, infinite
        return None
    return float(value)


def _avg(values: list[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return round(sum(present) / len(present), 1) if present else None


def summarize_latency(payloads: Iterable[Any]) -> LatencySummary:
    turns: list[TurnLatency] = []
    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        measures = {name: _measure(payload.get(name)) for name in _FIELDS}
        index = payload.get("turn")
        turn = index if isinstance(index, int) and not isinstance(index, bool) else len(turns) + 1
        turns.append(
            TurnLatency(turn=turn, interrupted=payload.get("interrupted") is True, **measures)
        )
    return LatencySummary(
        turns=turns,
        interrupted_count=sum(t.interrupted for t in turns),
        avg_stt_ms=_avg([t.stt_ms for t in turns]),
        avg_llm_first_token_ms=_avg([t.llm_first_token_ms for t in turns]),
        avg_tts_first_byte_ms=_avg([t.tts_first_byte_ms for t in turns]),
    )
