"""Registry of channel adapters (`dict[str, Channel]`), looked up by `Call.channel`."""

from __future__ import annotations

from voicelab.channels.base import Channel
from voicelab.core.errors import UnknownChannel

DEV_ONLY_CHANNELS = frozenset({"web"})


class ChannelRegistry:
    """Maps a channel name (`slack`, `web`) to its adapter.

    The dev/test-only `web` channel is refused when `app_env == "prod"`.
    """

    def __init__(self, app_env: str = "dev") -> None:
        self.app_env = app_env
        self._channels: dict[str, Channel] = {}

    def register(self, channel: Channel) -> None:
        name = channel.name
        if not name:
            raise ValueError("a channel needs a non-empty name")
        if name in DEV_ONLY_CHANNELS and self.app_env == "prod":
            raise UnknownChannel(f"channel {name!r} is not available in production")
        if name in self._channels:
            raise ValueError(f"channel {name!r} is already registered")
        self._channels[name] = channel

    def get(self, name: str) -> Channel:
        try:
            return self._channels[name]
        except KeyError:
            raise UnknownChannel(f"unknown channel {name!r}") from None

    def names(self) -> list[str]:
        return sorted(self._channels)

    def __contains__(self, name: object) -> bool:
        return name in self._channels
