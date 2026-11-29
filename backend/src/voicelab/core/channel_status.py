"""Connection state of the channel adapters, as a small interface.

No adapter exists yet: T-040 (Slack) implements `ChannelStatusProvider` and plugs it in
through the `get_channel_status_provider` dependency of `voicelab.api.status`.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field


class ChannelStatus(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"name": "slack", "connected": True, "detail": "socket mode"}]
        }
    )

    name: str = Field(description="Channel name, e.g. `slack`.")
    connected: bool | None = Field(
        description="`true` connected, `false` disconnected, `null` unknown or not configured."
    )
    detail: str = Field(default="", description="Short state, never a URL or a token.")


class ChannelStatusProvider(Protocol):
    async def statuses(self) -> list[ChannelStatus]: ...


class NoChannels:
    """Default provider while no channel adapter is implemented."""

    async def statuses(self) -> list[ChannelStatus]:
        return []
