"""Channel abstraction. API, agent and DB never import Slack (or any chat SDK) directly.

Adding a channel = writing a new adapter implementing `Channel` under `voicelab/channels/<name>/`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ChannelUser:
    id: str
    display_name: str
    avatar_url: str | None = None


@dataclass(frozen=True)
class ChannelStatus:
    name: str
    connected: bool
    detail: str | None = None


@dataclass(frozen=True)
class StartedCall:
    """Result of `CallsPort.start_call`."""

    call_id: str
    join_url: str
    title: str
    channel_call_id: str | None
    reason: str | None


class CallsPort(Protocol):
    """What a channel adapter may ask of the core (implemented by core.services.calls)."""

    async def start_call(
        self,
        *,
        channel: str,
        user_id: str,
        conversation_id: str | None,
        reason: str | None,
    ) -> StartedCall:
        """Create Call(ringing), LiveKit room, dispatch agent, join key, register the call on
        the channel (`Channel.register_call`). Does NOT post the card: the caller does."""
        ...

    async def mark_rejected(self, *, channel_call_id: str, user_id: str | None) -> None: ...

    def is_user_allowed(self, *, channel: str, user_id: str) -> bool: ...


# respond(text_or_blocks) used by slash commands to answer in_channel when posting is impossible
Responder = Callable[..., Awaitable[None]]


class Channel(Protocol):
    name: str

    async def start(self, calls: CallsPort) -> None:
        """Begin receiving commands/events (e.g. Socket Mode). Must not block."""
        ...

    async def stop(self) -> None: ...

    async def status(self) -> ChannelStatus: ...

    async def register_call(self, *, call_id: str, join_url: str, title: str, user_id: str) -> str:
        """Register the call with the chat platform; returns the platform call id
        (Slack `calls.add` -> call.id)."""
        ...

    async def post_call_card(
        self,
        *,
        channel_call_id: str,
        user_id: str,
        conversation_id: str | None,
        fallback_url: str | None = None,
    ) -> None:
        """Post the call card. `conversation_id=None` => open a DM with `user_id` first.
        If the platform can't render a call card, post a button linking to `fallback_url`."""
        ...

    async def add_participant(self, *, channel_call_id: str, user_id: str) -> None: ...

    async def remove_participant(self, *, channel_call_id: str, user_id: str) -> None: ...

    async def end_call(self, *, channel_call_id: str, duration_s: int) -> None: ...

    async def notify(self, *, user_id: str, conversation_id: str | None, text: str) -> None: ...

    async def search_users(self, query: str, limit: int = 10) -> list[ChannelUser]: ...
