"""`/v1/calls`: create, list, detail, hangup and transcript deletion (T-031).

The one-time join exchange is in `join.py` (public) and the LiveKit webhook in `webhooks.py`.
Join keys and join URLs appear exactly once, in the `createCall` response.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import unicodedata
from datetime import datetime
from typing import Annotated, Any

import structlog
from fastapi import Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, select

from voicelab.api.auth import v1_router
from voicelab.api.deps import Calls, Channels, Clock, Lifecycle, SessionFactory
from voicelab.api.errors import ApiError, ErrorCode, ProblemDetail
from voicelab.core.errors import CallNotFound, ChannelFailed
from voicelab.core.models import (
    TERMINAL_STATUSES,
    Call,
    CallEvent,
    CallStatus,
    TranscriptTurn,
)
from voicelab.core.services.call_metrics import TURN_LATENCY_EVENT, summarize_latency

router = v1_router(tags=["calls"])
log = structlog.get_logger("voicelab.api.calls")

CARD_TIMEOUT_S = 10.0
HANGUP_ATTEMPTS = 3
NO_STORE = "no-store"
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
DETAIL_CAP = 2000  # events and transcript turns returned by getCall (each)
CURSOR_PREFIX = "v1:"
ULID_LENGTH = 26
_ULID_ALPHABET = frozenset("0123456789ABCDEFGHJKMNPQRSTVWXYZ")

_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": ProblemDetail, "description": "Unknown call (`call_not_found`)."}
}


def _clean(value: str, *, allow_space: bool) -> str:
    """Reject control, format and line/paragraph separator characters (and spaces if asked)."""
    for char in value:
        category = unicodedata.category(char)
        if category[0] == "C" or category in ("Zl", "Zp") or (not allow_space and category == "Zs"):
            raise ValueError("contains forbidden characters")
    return value


# --------------------------------------------------------------------------- models


class CreateCallRequest(BaseModel):
    """Start an outgoing call to a channel user."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {"channel": "slack", "user_id": "U024BE7LH", "reason": "Point sur le budget"},
                {"channel": "slack", "user_id": "U024BE7LH", "conversation_id": "C024BE91L"},
            ]
        },
    )

    channel: str = Field(
        pattern=r"^[a-z][a-z0-9_-]{0,15}$", description="Channel name, e.g. `slack` or `web`."
    )
    user_id: str = Field(
        min_length=1, max_length=64, description="Identifier of the user on the channel."
    )
    conversation_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Where to post the card. `null`: a direct message to the user.",
    )
    reason: str | None = Field(
        default=None,
        max_length=200,
        description="Why the agent calls; announced on arrival. Plain text, one line.",
    )

    @field_validator("user_id", "conversation_id")
    @classmethod
    def _identifier(cls, value: str | None) -> str | None:
        return None if value is None else _clean(value, allow_space=False)

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _clean(value, allow_space=True).strip() or None


class CallOut(BaseModel):
    """A call. Never contains a join key or a join URL."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": "01JABCDEFGHJKMNPQRSTVWXYZ0",
                    "status": "completed",
                    "channel": "slack",
                    "user_id": "U024BE7LH",
                    "conversation_id": None,
                    "channel_call_id": "R0123456789",
                    "reason": "Point sur le budget",
                    "created_at": "2026-01-01T10:00:00Z",
                    "started_at": "2026-01-01T10:00:20Z",
                    "ended_at": "2026-01-01T10:02:20Z",
                    "duration_s": 120,
                }
            ]
        }
    )

    id: str
    status: CallStatus
    channel: str
    user_id: str
    conversation_id: str | None
    channel_call_id: str | None
    reason: str | None
    created_at: datetime
    started_at: datetime | None
    ended_at: datetime | None
    duration_s: int | None = Field(description="Whole seconds; `null` until the call ends.")


class CallCreated(CallOut):
    join_url: str = Field(
        description="One-time join link (valid 5 minutes). Returned ONLY here: never stored, "
        "never logged. The response is `Cache-Control: no-store`."
    )


class CallList(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{"items": [], "next_cursor": None}]})

    items: list[CallOut]
    next_cursor: str | None = Field(
        description="Opaque cursor for the next (older) page, `null` on the last page."
    )


class CallEventOut(BaseModel):
    id: str
    type: str
    payload: dict[str, Any]
    at: datetime


class TranscriptTurnOut(BaseModel):
    role: str = Field(description="`user` or `agent`.")
    text: str
    at_ms: int = Field(description="Milliseconds since the call became active.")


class TurnLatencyOut(BaseModel):
    turn: int
    stt_ms: float | None
    llm_first_token_ms: float | None
    tts_first_byte_ms: float | None
    interrupted: bool


class LatencyOut(BaseModel):
    """Derived from the `turn.latency` events (written by the agent). Empty when absent."""

    turn_count: int
    interrupted_count: int
    avg_stt_ms: float | None
    avg_llm_first_token_ms: float | None
    avg_tts_first_byte_ms: float | None
    turns: list[TurnLatencyOut]


class CallDetail(CallOut):
    events: list[CallEventOut]
    transcript: list[TranscriptTurnOut]
    latency: LatencyOut
    truncated: bool = Field(
        description=f"True when `events` or `transcript` hold only the first {DETAIL_CAP} items."
    )


# --------------------------------------------------------------------------- helpers


def to_call_out(row: Call) -> dict[str, Any]:
    return {
        "id": row.id,
        "status": CallStatus(row.status),
        "channel": row.channel,
        "user_id": row.channel_user_id,
        "conversation_id": row.channel_conversation_id,
        "channel_call_id": row.channel_call_id,
        "reason": row.reason,
        "created_at": row.created_at,
        "started_at": row.started_at,
        "ended_at": row.ended_at,
        "duration_s": row.duration_s,
    }


def encode_cursor(call_id: str) -> str:
    return base64.urlsafe_b64encode((CURSOR_PREFIX + call_id).encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> str:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise ApiError(422, ErrorCode.INVALID_CURSOR, "The cursor is not valid.") from None
    call_id = raw.removeprefix(CURSOR_PREFIX)
    if (
        not raw.startswith(CURSOR_PREFIX)
        or len(call_id) != ULID_LENGTH
        or not set(call_id) <= _ULID_ALPHABET
    ):
        raise ApiError(422, ErrorCode.INVALID_CURSOR, "The cursor is not valid.")
    return call_id


async def _get_call(factory: SessionFactory, call_id: str) -> Call:
    async with factory() as session:
        row = await session.get(Call, call_id)
    if row is None:
        raise CallNotFound()
    return row


# --------------------------------------------------------------------------- routes


@router.post(
    "/calls",
    operation_id="createCall",
    summary="Start an outgoing call",
    status_code=201,
    response_model=CallCreated,
    responses={
        403: {"model": ProblemDetail, "description": "User not allowed (`user_not_allowed`)."},
        422: {
            "model": ProblemDetail,
            "description": "Validation error (`validation_error`) or unknown channel "
            "(`unknown_channel`).",
        },
        502: {
            "model": ProblemDetail,
            "description": "The channel failed (`channel_failed`); the call is recorded as "
            "`failed`.",
        },
        503: {
            "model": ProblemDetail,
            "description": "Room or agent dispatch failed (`room_failed`, `dispatch_failed`); "
            "the call is recorded as `failed`.",
        },
    },
)
async def create_call(
    body: CreateCallRequest,
    response: Response,
    calls: Calls,
    lifecycle: Lifecycle,
    channels: Channels,
    factory: SessionFactory,
) -> CallCreated:
    """Creates the call (`ringing`), its LiveKit room and agent dispatch, registers it on the
    channel and posts the call card (a direct message when `conversation_id` is `null`).
    The call becomes `missed` after 60 seconds without a join. The `join_url` is the only
    place the join key appears."""
    response.headers["Cache-Control"] = NO_STORE
    response.headers["Pragma"] = "no-cache"
    started = await calls.start_call(
        channel=body.channel,
        user_id=body.user_id,
        conversation_id=body.conversation_id,
        reason=body.reason,
    )
    lifecycle.schedule_missed_timer(started.call_id)
    adapter = channels.get(body.channel)
    try:
        async with asyncio.timeout(CARD_TIMEOUT_S):
            await adapter.post_call_card(
                channel_call_id=started.channel_call_id,
                user_id=body.user_id,
                conversation_id=body.conversation_id,
                fallback_url=started.join_url if started.channel_call_id is None else None,
            )
    except Exception as exc:
        log.warning("post_card_failed", call_id=started.call_id, error=type(exc).__name__)
        await lifecycle.finish_call(
            started.call_id,
            CallStatus.FAILED,
            event_type="call.failed",
            payload={"stage": "post_card", "error": type(exc).__name__},
            background=True,
        )
        raise ChannelFailed() from None
    row = await _get_call(factory, started.call_id)
    return CallCreated(**to_call_out(row), join_url=started.join_url)


@router.get(
    "/calls",
    operation_id="listCalls",
    summary="List calls",
    response_model=CallList,
    responses={
        422: {
            "model": ProblemDetail,
            "description": "Validation error (`validation_error`, `invalid_cursor`).",
        }
    },
)
async def list_calls(
    factory: SessionFactory,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Page size.")] = DEFAULT_LIMIT,
    cursor: Annotated[
        str | None, Query(max_length=128, description="`next_cursor` of the previous page.")
    ] = None,
    status: Annotated[
        list[CallStatus] | None, Query(description="Only these statuses (repeatable).")
    ] = None,
) -> CallList:
    """Newest first. The cursor is the id of the last item, so calls created meanwhile never
    shift or repeat the following pages."""
    stmt = select(Call).order_by(Call.id.desc()).limit(limit + 1)
    if cursor is not None:
        stmt = stmt.where(Call.id < decode_cursor(cursor))
    if status:
        stmt = stmt.where(Call.status.in_([s.value for s in set(status)]))
    async with factory() as session:
        rows = list((await session.scalars(stmt)).all())
    page = rows[:limit]
    return CallList(
        items=[CallOut(**to_call_out(r)) for r in page],
        next_cursor=encode_cursor(page[-1].id) if len(rows) > limit else None,
    )


@router.get(
    "/calls/{call_id}",
    operation_id="getCall",
    summary="Get a call with its events, transcript and latency",
    response_model=CallDetail,
    responses=_NOT_FOUND,
)
async def get_call(call_id: str, factory: SessionFactory) -> CallDetail:
    """At most 2000 events and 2000 transcript turns are returned (`truncated`).
    Events and transcript turns are ordered by time. `latency` comes from `turn.latency`
    events (turn index, `stt_ms`, `llm_first_token_ms`, `tts_first_byte_ms`, `interrupted`)."""
    async with factory() as session:
        row = await session.get(Call, call_id)
        if row is None:
            raise CallNotFound()
        # Columns, not entities: a payload that is not an object loads as is (read defensively).
        events = (
            await session.execute(
                select(CallEvent.id, CallEvent.type, CallEvent.payload, CallEvent.at)
                .where(CallEvent.call_id == call_id)
                .order_by(CallEvent.at, CallEvent.id)
                .limit(DETAIL_CAP + 1)
            )
        ).all()
        latency_payloads = (
            await session.scalars(
                select(CallEvent.payload)
                .where(CallEvent.call_id == call_id, CallEvent.type == TURN_LATENCY_EVENT)
                .order_by(CallEvent.at, CallEvent.id)
                .limit(DETAIL_CAP)
            )
        ).all()
        turns = (
            await session.scalars(
                select(TranscriptTurn)
                .where(TranscriptTurn.call_id == call_id)
                .order_by(TranscriptTurn.at_ms, TranscriptTurn.id)
                .limit(DETAIL_CAP + 1)
            )
        ).all()
    truncated = len(events) > DETAIL_CAP or len(turns) > DETAIL_CAP
    events, turns = events[:DETAIL_CAP], turns[:DETAIL_CAP]
    summary = summarize_latency(latency_payloads)
    return CallDetail(
        **to_call_out(row),
        events=[
            CallEventOut(
                id=e.id,
                type=e.type,
                payload=e.payload if isinstance(e.payload, dict) else {},
                at=e.at,
            )
            for e in events
        ],
        transcript=[TranscriptTurnOut(role=t.role, text=t.text, at_ms=t.at_ms) for t in turns],
        latency=LatencyOut(
            turn_count=len(summary.turns),
            interrupted_count=summary.interrupted_count,
            avg_stt_ms=summary.avg_stt_ms,
            avg_llm_first_token_ms=summary.avg_llm_first_token_ms,
            avg_tts_first_byte_ms=summary.avg_tts_first_byte_ms,
            turns=[TurnLatencyOut(**vars(t)) for t in summary.turns],
        ),
        truncated=truncated,
    )


@router.post(
    "/calls/{call_id}/hangup",
    operation_id="hangupCall",
    summary="Hang up a call",
    response_model=CallOut,
    responses=_NOT_FOUND,
)
async def hangup_call(call_id: str, factory: SessionFactory, lifecycle: Lifecycle) -> CallOut:
    """`ringing` becomes `missed` (event `call.cancelled`), `active` becomes `completed`
    (event `call.hangup`). The room and the channel call are closed in the background.
    Idempotent: a call that is already finished is returned unchanged with `200`."""
    row = await _get_call(factory, call_id)
    for _ in range(HANGUP_ATTEMPTS):
        status = CallStatus(row.status)
        if status in TERMINAL_STATUSES:
            break
        if status is CallStatus.RINGING:
            target, event = CallStatus.MISSED, "call.cancelled"
        else:
            target, event = CallStatus.COMPLETED, "call.hangup"
        await lifecycle.finish_call(
            call_id, target, event_type=event, payload={"by": "admin"}, background=True
        )
        row = await _get_call(factory, call_id)  # lost a race (e.g. joined meanwhile): retry
        if CallStatus(row.status) is target:
            break
    return CallOut(**to_call_out(row))


@router.delete(
    "/calls/{call_id}/transcript",
    operation_id="deleteTranscript",
    summary="Delete the transcript of a call",
    status_code=204,
    responses=_NOT_FOUND,
)
async def delete_transcript(call_id: str, factory: SessionFactory, clock: Clock) -> Response:
    """Removes every transcript turn. Idempotent (`204` again when nothing is left). An event
    `transcript.deleted` records the number of turns, never their text."""
    async with factory() as session, session.begin():
        if await session.get(Call, call_id) is None:
            raise CallNotFound()
        result = await session.execute(
            delete(TranscriptTurn).where(TranscriptTurn.call_id == call_id)
        )
        removed: int = getattr(result, "rowcount", 0) or 0
        if removed:
            session.add(
                CallEvent(
                    call_id=call_id,
                    type="transcript.deleted",
                    payload={"turns": removed},
                    at=clock(),
                )
            )
    log.info("transcript_deleted", call_id=call_id, turns=removed)
    return Response(status_code=204)
