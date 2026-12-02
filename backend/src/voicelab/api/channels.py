"""`GET /v1/channels/{channel}/users`: search the users of a chat channel (admin "call" button)."""

from __future__ import annotations

from typing import Annotated

import structlog
from fastapi import Path, Query
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from voicelab.api.auth import v1_router
from voicelab.api.deps import Channels
from voicelab.api.errors import ApiError, ErrorCode, ProblemDetail
from voicelab.core.errors import ChannelFailed

router = v1_router(tags=["channels"])
log = structlog.get_logger("voicelab.api.channels")

EXAMPLE_USER: dict[str, JsonValue] = {
    "id": "U0123ABCD",
    "displayName": "Ada Lovelace",
    "avatarUrl": "https://avatars.example.com/ada_72.png",
}


class ChannelUserOut(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [EXAMPLE_USER]})

    id: str = Field(description="Platform user id (a Slack user id for `slack`).")
    displayName: str = Field(description="Name to show in a picker.")
    avatarUrl: str | None = Field(default=None, description="Small avatar, or `null`.")


@router.get(
    "/channels/{channel}/users",
    operation_id="searchChannelUsers",
    summary="Search the users of a channel",
    response_model=list[ChannelUserOut],
    responses={
        200: {
            "description": "Matching active human users, at most `limit`.",
            "content": {"application/json": {"example": [EXAMPLE_USER]}},
        },
        422: {
            "model": ProblemDetail,
            "description": "Validation error (`validation_error`) or unknown channel "
            "(`unknown_channel`).",
        },
        502: {
            "model": ProblemDetail,
            "description": "The channel platform refused or failed (`channel_failed`).",
        },
        503: {
            "model": ProblemDetail,
            "description": "The channel platform is temporarily unavailable or rate limited "
            "(`service_unavailable`).",
        },
    },
)
async def search_channel_users(
    channel: Annotated[str, Path(min_length=1, max_length=32, description="Channel name.")],
    channels: Channels,
    q: Annotated[
        str, Query(min_length=1, max_length=64, description="Name fragment, case-insensitive.")
    ],
    limit: Annotated[int, Query(ge=1, le=25, description="Maximum number of users.")] = 10,
) -> list[ChannelUserOut]:
    """Looks users up on the chat platform (Slack: `users.list`, cached for five minutes). Only
    id, display name and avatar are returned, never an email address."""
    adapter = channels.get(channel)  # UnknownChannel -> 422 `unknown_channel`
    try:
        users = await adapter.search_users(q, limit)
    except ChannelFailed as exc:
        log.warning("channel_search_failed", channel=channel, error=type(exc).__name__)
        if exc.retryable:
            raise ApiError(
                503, ErrorCode.SERVICE_UNAVAILABLE, "The channel is temporarily unavailable."
            ) from None
        raise ApiError(502, "channel_failed", "The channel could not search users.") from None
    except Exception as exc:
        log.warning("channel_search_failed", channel=channel, error=type(exc).__name__)
        raise ApiError(502, "channel_failed", "The channel could not search users.") from None
    return [
        ChannelUserOut(id=u.id, displayName=u.display_name, avatarUrl=u.avatar_url)
        for u in users[:limit]
    ]
