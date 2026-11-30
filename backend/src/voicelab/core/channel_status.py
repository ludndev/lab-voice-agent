"""Connection state of the channel adapters, as a small interface.

`RegistryChannelStatuses` (T-040) reads the live adapters of the channel registry; it is plugged
in through the `get_channel_status_provider` dependency of `voicelab.api.status`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from typing import Protocol

import structlog
from pydantic import BaseModel, ConfigDict, Field

from voicelab.core.channels import DEV_ONLY_CHANNELS, ChannelRegistry

log = structlog.get_logger("voicelab.core.channel_status")

ADAPTER_STATUS_TIMEOUT_S = 3.0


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
    """Provider without any channel (tests, apps that never built a registry)."""

    async def statuses(self) -> list[ChannelStatus]:
        return []


class RegistryChannelStatuses:
    """One entry per registered chat channel (dev-only ones are left out) plus a
    `not_configured` entry (`connected: null`) for each expected channel that is not registered.
    A failing adapter never fails the listing: it shows as `status_unavailable`."""

    def __init__(
        self,
        registry: Callable[[], ChannelRegistry | None],
        expected: Sequence[str] = ("slack",),
    ) -> None:
        self._registry = registry
        self._expected = tuple(expected)

    async def _one(self, registry: ChannelRegistry, name: str) -> ChannelStatus:
        try:
            async with asyncio.timeout(ADAPTER_STATUS_TIMEOUT_S):
                status = await registry.get(name).status()
        except Exception as exc:
            log.warning("channel_status_failed", channel=name, error=type(exc).__name__)
            return ChannelStatus(name=name, connected=None, detail="status_unavailable")
        return ChannelStatus(name=name, connected=status.connected, detail=status.detail or "")

    async def statuses(self) -> list[ChannelStatus]:
        registry = self._registry()
        names = [n for n in (registry.names() if registry else []) if n not in DEV_ONLY_CHANNELS]
        found: list[ChannelStatus] = []
        if registry is not None:
            found = list(await asyncio.gather(*(self._one(registry, n) for n in names)))
        missing = [
            ChannelStatus(name=n, connected=None, detail="not_configured")
            for n in self._expected
            if n not in names
        ]
        return sorted([*found, *missing], key=lambda s: s.name)
