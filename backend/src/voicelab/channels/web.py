"""Dev/test-only `web` channel: a no-op adapter so a call and its join URL can be created
without any chat platform. Never registered in production (see `core.channels`)."""

from __future__ import annotations

from voicelab.channels.base import CallsPort, ChannelStatus, ChannelUser
from voicelab.core.channels import ChannelRegistry

NAME = "web"
DEV_USER = ChannelUser(id="web-dev-user", display_name="Dev User")


class WebChannel:
    name = NAME

    async def start(self, calls: CallsPort) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def status(self) -> ChannelStatus:
        return ChannelStatus(name=self.name, connected=True, detail="dev only")

    async def register_call(
        self, *, call_id: str, join_url: str, title: str, user_id: str
    ) -> str | None:
        return f"web-{call_id}"

    async def post_call_card(
        self,
        *,
        channel_call_id: str | None,
        user_id: str,
        conversation_id: str | None,
        fallback_url: str | None = None,
    ) -> None:
        return None

    async def add_participant(self, *, channel_call_id: str, user_id: str) -> None:
        return None

    async def remove_participant(self, *, channel_call_id: str, user_id: str) -> None:
        return None

    async def end_call(self, *, channel_call_id: str, duration_s: int) -> None:
        return None

    async def notify(self, *, user_id: str, conversation_id: str | None, text: str) -> None:
        return None

    async def search_users(self, query: str, limit: int = 10) -> list[ChannelUser]:
        return [DEV_USER][: max(0, limit)]


def register_web_channel(registry: ChannelRegistry) -> bool:
    """Register the `web` channel unless the registry is in production. True if registered."""
    if registry.app_env == "prod":
        return False
    registry.register(WebChannel())
    return True
