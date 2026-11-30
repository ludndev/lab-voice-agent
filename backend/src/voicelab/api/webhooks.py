"""`POST /webhooks/livekit`: PUBLIC, signature-verified LiveKit webhooks.

Authentication is the `Authorization` header: a JWT signed with the LiveKit API secret whose
`sha256` claim is the base64 SHA-256 of the RAW request body. The body is read as bytes (size
capped) BEFORE any JSON parsing and nothing in it is trusted until both the signature and the
hash check out. Every verification failure is the same bare `401`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

import structlog
from fastapi import APIRouter, Request
from google.protobuf.json_format import Parse
from livekit.api import TokenVerifier
from livekit.protocol.models import DisconnectReason, ParticipantInfo
from livekit.protocol.webhook import WebhookEvent
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select, update

from voicelab.api.deps import AppSettings, Clock, Lifecycle, SessionFactory
from voicelab.api.errors import ApiError, ErrorCode, ProblemDetail
from voicelab.core.models import TERMINAL_STATUSES, Call, CallEvent, CallStatus
from voicelab.core.services.livekit import USER_IDENTITY_PREFIX

router = APIRouter(tags=["webhooks"])
log = structlog.get_logger("voicelab.api.webhooks")

MAX_BODY_BYTES = 64 * 1024
ROOM_PREFIX = "call-"
WEBHOOK_CONTENT_TYPE = "application/webhook+json"
_AGENT_KIND = ParticipantInfo.Kind.AGENT
# The OLD connection of an identity that reconnected: not a hang-up of the call.
_SUPERSEDED = frozenset({DisconnectReason.DUPLICATE_IDENTITY, DisconnectReason.MIGRATION})
SESSION_EVENT = "participant.session"


class WebhookAck(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{"ok": True}]})

    ok: bool


def _unauthorized() -> ApiError:
    # Deliberately no detail about WHY (missing, malformed, expired, wrong key, hash mismatch).
    return ApiError(
        401,
        ErrorCode.UNAUTHORIZED,
        "Invalid webhook signature.",
        headers={"Cache-Control": "no-store"},
    )


def _verify(authorization: str | None, raw: bytes, settings: AppSettings) -> None:
    """Raise the bare 401 unless `authorization` is a valid LiveKit JWT bound to `raw`."""
    if not authorization:
        raise _unauthorized()
    token = authorization.strip()
    if token[:7].lower() == "bearer ":
        token = token[7:].strip()
    try:
        verifier = TokenVerifier(
            settings.livekit_api_key, settings.livekit_api_secret.get_secret_value()
        )
        claims = verifier.verify(token)
        expected = base64.b64decode(claims.sha256 or "", validate=True)
    except Exception:
        raise _unauthorized() from None
    if not expected or not hmac.compare_digest(expected, hashlib.sha256(raw).digest()):
        raise _unauthorized()


async def _read_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise _too_large()
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_BODY_BYTES:
            raise _too_large()
        chunks.append(chunk)
    return b"".join(chunks)


def _too_large() -> ApiError:
    return ApiError(413, ErrorCode.PAYLOAD_TOO_LARGE, "The request body is too large.")


def _parse(raw: bytes) -> WebhookEvent:
    try:
        text = raw.decode("utf-8")
        if not isinstance(json.loads(text), dict):
            raise ValueError("not an object")
        return Parse(text, WebhookEvent(), ignore_unknown_fields=True)
    except Exception:
        raise ApiError(
            400, ErrorCode.INVALID_PAYLOAD, "The webhook payload is malformed."
        ) from None


async def _load_call(factory: SessionFactory, call_id: str, room: str) -> Any:
    async with factory() as session:
        return (
            await session.execute(
                select(Call.id, Call.status, Call.room_name).where(
                    Call.id == call_id, Call.room_name == room
                )
            )
        ).first()


async def _session_rows(session: Any, call_id: str) -> list[Any]:
    """The (at most a few) session records of a call. One row is kept per call; a concurrent
    insert race can leave a second one, which the next write prunes."""
    rows = await session.execute(
        select(CallEvent.id, CallEvent.payload)
        .where(CallEvent.call_id == call_id, CallEvent.type == SESSION_EVENT)
        .order_by(CallEvent.id.desc())
        .limit(5)
    )
    return list(rows)


def _newest(rows: list[Any]) -> tuple[str, int, str] | None:
    """(sid, joined_ms, row id) of the newest session, by LiveKit's `joined_at`."""
    best: tuple[str, int, str] | None = None
    for row in rows:
        p = row.payload
        if not isinstance(p, dict) or not isinstance(p.get("sid"), str):
            continue
        ms = p.get("joined_ms")
        ms = ms if isinstance(ms, int) and not isinstance(ms, bool) else 0
        if best is None or ms > best[1]:
            best = (p["sid"], ms, row.id)
    return best


def joined_ms(participant: Any, fallback_ms: int) -> int:
    """When the session joined, from LiveKit (`joined_at_ms`, else `joined_at` seconds); the
    reception time only when the event carries none."""
    return participant.joined_at_ms or participant.joined_at * 1000 or fallback_ms


async def _record_sid(
    factory: SessionFactory, call_id: str, sid: str, joined: int, at: Any
) -> None:
    """Keep ONLY the newest session (sid + join time) of the call, as a single row. Redelivered
    or out-of-order `participant_joined` events never move it backwards."""
    if not sid:
        return
    async with factory() as session, session.begin():
        rows = await _session_rows(session, call_id)
        current = _newest(rows)
        if current is not None and (current[0] == sid or current[1] >= joined):
            return
        payload = {"sid": sid, "joined_ms": joined}
        if current is None:
            session.add(CallEvent(call_id=call_id, type=SESSION_EVENT, payload=payload, at=at))
            return
        await session.execute(
            update(CallEvent).where(CallEvent.id == current[2]).values(payload=payload, at=at)
        )
        stale = [r.id for r in rows if r.id != current[2]]
        if stale:
            await session.execute(delete(CallEvent).where(CallEvent.id.in_(stale)))


async def _is_stale_left(factory: SessionFactory, call_id: str, sid: str) -> bool:
    """A `participant_left` for a session that is not the newest one we saw join."""
    if not sid:
        return False
    async with factory() as session:
        current = _newest(await _session_rows(session, call_id))
    return current is not None and current[0] != sid


@router.post(
    "/webhooks/livekit",
    operation_id="receiveLivekitWebhook",
    summary="Receive a LiveKit webhook",
    response_model=WebhookAck,
    openapi_extra={
        "security": [],
        "requestBody": {
            "required": True,
            "description": (
                "LiveKit `WebhookEvent` as JSON, content type `application/webhook+json`. "
                "The `Authorization` header (no `Bearer` prefix) is a JWT signed with the "
                "LiveKit API secret whose `sha256` claim is the base64 SHA-256 of the raw body; "
                "any other value is refused with `401`."
            ),
            "content": {
                WEBHOOK_CONTENT_TYPE: {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "event": {"type": "string", "examples": ["participant_joined"]},
                            "id": {"type": "string"},
                            "createdAt": {"type": "string"},
                            "room": {"type": "object", "properties": {"name": {"type": "string"}}},
                            "participant": {
                                "type": "object",
                                "properties": {"identity": {"type": "string"}},
                            },
                        },
                    }
                }
            },
        },
    },
    responses={
        400: {
            "model": ProblemDetail,
            "description": "Valid signature, malformed payload (`invalid_payload`).",
        },
        401: {
            "model": ProblemDetail,
            "description": "Missing or invalid signature (`unauthorized`).",
        },
        413: {"model": ProblemDetail, "description": "Body over 64 KiB (`payload_too_large`)."},
    },
)
async def receive_livekit_webhook(
    request: Request,
    settings: AppSettings,
    factory: SessionFactory,
    lifecycle: Lifecycle,
    clock: Clock,
) -> WebhookAck:
    """Handles `participant_joined` (call becomes `active`), `participant_left` (call
    `completed`) and `room_finished`. Other events, agent participants, unknown rooms and
    unknown identities are acknowledged and ignored. Replays and duplicates are no-ops."""
    authorization = request.headers.get("authorization")
    if not authorization:
        raise _unauthorized()
    raw = await _read_body(request)
    _verify(authorization, raw, settings)
    event = _parse(raw)  # only now is the content trusted

    name = event.event
    room = event.room.name
    if name in ("participant_joined", "participant_left"):
        participant = event.participant
        identity = participant.identity
        if (
            participant.kind == _AGENT_KIND
            or not identity.startswith(USER_IDENTITY_PREFIX)
            or not room.startswith(ROOM_PREFIX)
        ):
            return WebhookAck(ok=True)
        call_id = identity.removeprefix(USER_IDENTITY_PREFIX)
    elif name == "room_finished" and room.startswith(ROOM_PREFIX):
        call_id = room.removeprefix(ROOM_PREFIX)
    else:
        return WebhookAck(ok=True)

    call = await _load_call(factory, call_id, room)
    if call is None:  # unknown call, or a room that is not the call's room
        log.info("webhook_ignored", webhook_event=name)
        return WebhookAck(ok=True)

    status = CallStatus(call.status)
    if name == "participant_joined":
        now = clock()
        await _record_sid(
            factory,
            call_id,
            event.participant.sid,
            joined_ms(event.participant, int(now.timestamp() * 1000)),
            now,
        )
        applied = await lifecycle.mark_active(
            call_id, event_type="call.active", payload={"via": "webhook"}
        )
        if applied:
            lifecycle.spawn_participant_add(call_id)
        log.info("webhook_handled", webhook_event=name, call_id=call_id, applied=applied)
    elif name == "participant_left":
        superseded = event.participant.disconnect_reason in _SUPERSEDED
        if superseded or await _is_stale_left(factory, call_id, event.participant.sid):
            log.info("webhook_ignored", webhook_event=name, call_id=call_id, superseded=superseded)
        elif status not in TERMINAL_STATUSES:
            # A user who left was in the room: a lost or late `participant_joined` must not
            # turn a real call into `missed`.
            if status is CallStatus.RINGING:
                await lifecycle.mark_active(
                    call_id, event_type="call.active", payload={"via": "webhook"}
                )
            applied = await lifecycle.finish_call(
                call_id,
                CallStatus.COMPLETED,
                event_type="call.completed",
                payload={"reason": "participant_left"},
                background=True,
                remove_participant=True,
            )
            log.info("webhook_handled", webhook_event=name, call_id=call_id, applied=applied)
    else:  # room_finished
        if status not in TERMINAL_STATUSES:
            to, event_type = (
                (CallStatus.MISSED, "call.missed")
                if status is CallStatus.RINGING
                else (CallStatus.COMPLETED, "call.completed")
            )
            applied = await lifecycle.finish_call(
                call_id,
                to,
                event_type=event_type,
                payload={"reason": "room_finished"},
                background=True,
            )
            log.info("webhook_handled", webhook_event=name, call_id=call_id, applied=applied)
    return WebhookAck(ok=True)
