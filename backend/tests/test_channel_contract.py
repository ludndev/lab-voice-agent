"""The Channel contract must be able to express a platform without a native call object."""

from voicelab.channels.base import CallsPort, Channel, ChannelStatus, ChannelUser


class _NoNativeCallChannel:
    name = "stub"

    async def start(self, calls: CallsPort) -> None: ...

    async def stop(self) -> None: ...

    async def status(self) -> ChannelStatus:
        return ChannelStatus(name=self.name, connected=True)

    async def register_call(
        self, *, call_id: str, join_url: str, title: str, user_id: str
    ) -> str | None:
        return None  # platform cannot create the call: caller posts the fallback button

    async def post_call_card(
        self,
        *,
        channel_call_id: str | None,
        user_id: str,
        conversation_id: str | None,
        fallback_url: str | None = None,
    ) -> None:
        self.posted = (channel_call_id, fallback_url)

    async def add_participant(self, *, channel_call_id: str, user_id: str) -> None: ...

    async def remove_participant(self, *, channel_call_id: str, user_id: str) -> None: ...

    async def end_call(self, *, channel_call_id: str, duration_s: int) -> None: ...

    async def notify(self, *, user_id: str, conversation_id: str | None, text: str) -> None: ...

    async def search_users(self, query: str, limit: int = 10) -> list[ChannelUser]:
        return []


async def test_channel_without_native_call_follows_protocol() -> None:
    ch: Channel = _NoNativeCallChannel()  # pyright enforces the Protocol here
    assert await ch.register_call(call_id="c", join_url="u", title="t", user_id="U") is None
    await ch.post_call_card(
        channel_call_id=None, user_id="U", conversation_id=None, fallback_url="https://x/join"
    )
    assert ch.__dict__["posted"] == (None, "https://x/join")
