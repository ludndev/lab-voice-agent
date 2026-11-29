"""`POST /v1/calls/{call_id}/join`: PUBLIC one-time exchange of a join key for a LiveKit token.

No bearer: the single-use join key (256 bits, 5 minutes, hash-only in the database) is the
credential. It travels in the request BODY, never in a URL of this API (the join page reads `k`
from its own address and POSTs it). Every failure (unknown call, wrong key, key used, key
expired, call over) is the SAME `410 join_gone` problem: the specific reason goes to the logs
only (no key), so the endpoint is not an oracle.
"""

from __future__ import annotations

import structlog
from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from voicelab.api.deps import AppSettings, Clock, SessionFactory
from voicelab.api.errors import ApiError, ErrorCode, ProblemDetail
from voicelab.api.ratelimit import JoinRateLimits
from voicelab.core.errors import JoinKeyError
from voicelab.core.models import Call
from voicelab.core.services.calls import consume_join_key
from voicelab.core.services.livekit import JOIN_TOKEN_TTL, mint_join_token

router = APIRouter(prefix="/v1", tags=["calls"])
log = structlog.get_logger("voicelab.api.join")

NO_STORE = {"Cache-Control": "no-store"}
GONE_DETAIL = "This join link is no longer valid."
MAX_BODY_KEY_LENGTH = 2048  # structural bound only; real keys are 43 characters


class JoinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"key": "<key>"}]})

    key: str = Field(
        min_length=1,
        max_length=MAX_BODY_KEY_LENGTH,
        description="The `k` value of the join link. Single use.",
    )


class JoinResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "livekit_url": "wss://livekit.example.com",
                    "token": "<livekit access token>",
                    "identity": "user-01JABCDEFGHJKMNPQRSTVWXYZ0",
                    "room": "call-01JABCDEFGHJKMNPQRSTVWXYZ0",
                    "expires_in": 300,
                }
            ]
        }
    )

    livekit_url: str = Field(description="WebSocket URL of the LiveKit server for browsers.")
    token: str = Field(description="LiveKit access token (microphone only). Never log it.")
    identity: str
    room: str
    expires_in: int = Field(description="Seconds during which the token can start a connection.")


def _gone() -> ApiError:
    return ApiError(410, ErrorCode.JOIN_GONE, GONE_DETAIL, title="Gone", headers=NO_STORE)


@router.post(
    "/calls/{call_id}/join",
    operation_id="joinCall",
    summary="Exchange a one-time join key for a LiveKit token",
    response_model=JoinResponse,
    openapi_extra={"security": []},
    responses={
        410: {
            "model": ProblemDetail,
            "description": "The key is unknown, used, expired, or the call is over "
            "(`join_gone`, always the same answer).",
        },
        422: {"model": ProblemDetail, "description": "Malformed body (`validation_error`)."},
        429: {
            "model": ProblemDetail,
            "description": "Too many attempts (`too_many_requests`); see `Retry-After`.",
        },
    },
)
async def join_call(
    call_id: str,
    body: JoinRequest,
    request: Request,
    response: Response,
    settings: AppSettings,
    factory: SessionFactory,
    clock: Clock,
) -> JoinResponse:
    """Public (no bearer token): the join key in the body is the credential, consumed
    atomically. The call stays `ringing` until LiveKit reports the participant. Rate limited
    per client address and per call (in memory, per process). Never cached."""
    response.headers["Cache-Control"] = "no-store"
    limits: JoinRateLimits = request.app.state.join_limits
    client = request.client.host if request.client else "unknown"
    retry_after = limits.check(client, call_id)
    if retry_after is not None:
        raise ApiError(
            429,
            ErrorCode.TOO_MANY_REQUESTS,
            "Too many attempts. Try again later.",
            headers={**NO_STORE, "Retry-After": str(retry_after)},
        )
    now = clock()
    try:
        async with factory() as session, session.begin():
            await consume_join_key(session, call_id, body.key, now=now)
            call = await session.get(Call, call_id)
    except JoinKeyError as exc:
        # The precise reason stays in the logs; never the key, only a bounded call id.
        log.info("join_refused", call_id=call_id[:26], reason=exc.code)
        raise _gone() from None
    if call is None:  # cannot happen (the key row references the call); same answer anyway
        raise _gone()
    minted = mint_join_token(settings, call, now)
    log.info("join_token_issued", call_id=call.id)
    return JoinResponse(
        livekit_url=settings.livekit_public_url,
        token=minted.token,
        identity=minted.identity,
        room=minted.room_name,
        expires_in=int(JOIN_TOKEN_TTL.total_seconds()),
    )
