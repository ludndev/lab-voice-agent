"""Slack adapter: calls, cards, errors, status, connection lifecycle. Offline (fake client)."""

from __future__ import annotations

import io
import logging
from typing import Any

import pytest
import structlog

from slack_fakes import (
    CALLS_ADD_OK,
    FakeCalls,
    FakeWebClient,
    HandlerFactory,
    Sleeper,
    fake_token,
    make_channel,
    slack_error,
    wait_until,
)
from voicelab.channels.slack import blocks
from voicelab.channels.slack.client import SlackFailure
from voicelab.core.errors import ChannelFailed

# ---------------------------------------------------------------- calls.add: knobs matrix


@pytest.mark.parametrize(
    ("created_by", "invite", "expected_creator", "expected_users"),
    [
        ("requester", True, "U111", [{"slack_id": "U111"}]),
        ("requester", False, "U111", None),
        ("UFIXED1", True, "UFIXED1", [{"slack_id": "U111"}]),
        ("UFIXED1", False, "UFIXED1", None),
    ],
)
async def test_calls_add_argument_matrix(
    created_by: str, invite: bool, expected_creator: str, expected_users: Any
) -> None:
    client = FakeWebClient()
    channel = make_channel(client, created_by=created_by, invite_user=invite)
    result = await channel.register_call(
        call_id="CALL1",
        join_url="https://lab.example.org/join/?id=CALL1&k=s",
        title="Hi",
        user_id="U111",
    )
    assert result == CALLS_ADD_OK["call"]["id"]  # type: ignore[index]
    (kwargs,) = client.named("calls.add")
    assert kwargs["external_unique_id"] == "CALL1"
    assert kwargs["join_url"] == "https://lab.example.org/join/?id=CALL1&k=s"
    assert kwargs["created_by"] == expected_creator
    assert kwargs["title"] == "Hi"
    if expected_users is None:
        assert "users" not in kwargs
    else:
        assert kwargs["users"] == expected_users


async def test_calls_add_title_is_sanitised() -> None:
    client = FakeWebClient()
    channel = make_channel(client)
    await channel.register_call(
        call_id="C", join_url="https://x/j", title="<!channel>\x00 " + "a" * 500, user_id="U1"
    )
    title = client.named("calls.add")[0]["title"]
    assert "<" not in title and ">" not in title and "\x00" not in title
    assert len(title) <= blocks.MAX_TITLE_CHARS


@pytest.mark.parametrize(
    "code",
    [
        "not_allowed_token_type",
        "invalid_created_by",
        "missing_scope",
        "no_permission",
        "not_authorized",
        "access_denied",
        "enterprise_is_restricted",
    ],
)
async def test_calls_add_cannot_create_returns_none(code: str) -> None:
    client = FakeWebClient()
    client.push("calls.add", slack_error(code))
    channel = make_channel(client)
    assert await channel.register_call(call_id="C", join_url="u", title="t", user_id="U1") is None
    assert len(client.named("calls.add")) == 1  # no hidden retry at this layer


@pytest.mark.parametrize(
    ("code", "retryable"),
    [
        ("ratelimited", True),
        ("internal_error", True),
        ("fatal_error", True),
        ("service_unavailable", True),
        ("request_timeout", True),
        ("channel_not_found", False),
        ("invalid_auth", False),
        ("token_revoked", False),
        ("account_inactive", False),
        ("user_not_found", False),
        ("invalid_arguments", False),
        ("something_new", False),
    ],
)
async def test_calls_add_failure_raises_channel_failed(code: str, retryable: bool) -> None:
    client = FakeWebClient()
    client.push("calls.add", slack_error(code))
    channel = make_channel(client)
    with pytest.raises(ChannelFailed) as info:
        await channel.register_call(call_id="C", join_url="u", title="t", user_id="U1")
    assert isinstance(info.value, SlackFailure)
    assert info.value.slack_error == code
    assert info.value.retryable is retryable
    assert str(info.value) == f"slack error: {code}"


async def test_calls_add_malformed_response_is_a_failure() -> None:
    client = FakeWebClient()
    client.push("calls.add", {"ok": True})
    with pytest.raises(SlackFailure, match="invalid_response"):
        await make_channel(client).register_call(call_id="C", join_url="u", title="t", user_id="U")


async def test_calls_add_timeout_and_connection_errors() -> None:
    client = FakeWebClient()
    client.delay["calls.add"] = 5
    channel = make_channel(client, api_timeout_s=0.05)
    with pytest.raises(SlackFailure) as info:
        await channel.register_call(call_id="C", join_url="u", title="t", user_id="U")
    assert info.value.slack_error == "timeout"
    assert info.value.retryable

    client = FakeWebClient()
    client.push("calls.add", ConnectionResetError("boom " + fake_token()))
    with pytest.raises(SlackFailure) as info:
        await make_channel(client).register_call(call_id="C", join_url="u", title="t", user_id="U")
    assert info.value.slack_error == "unexpected_error"
    assert fake_token() not in str(info.value)


# ---------------------------------------------------------------- cards


async def test_card_in_channel_uses_call_block() -> None:
    client = FakeWebClient()
    await make_channel(client).post_call_card(
        channel_call_id="R1", user_id="U1", conversation_id="C123"
    )
    assert client.named("conversations.open") == []
    (kwargs,) = client.named("chat.postMessage")
    assert kwargs["channel"] == "C123"
    assert kwargs["blocks"] == [{"type": "call", "call_id": "R1"}]
    assert kwargs["text"] == blocks.CARD_TEXT


async def test_card_without_conversation_opens_a_dm() -> None:
    client = FakeWebClient()
    await make_channel(client).post_call_card(
        channel_call_id="R1", user_id="U1", conversation_id=None
    )
    assert client.named("conversations.open") == [{"users": "U1"}]
    assert client.named("chat.postMessage")[0]["channel"] == "D0LAN2Q65"


async def test_card_fallback_button() -> None:
    client = FakeWebClient()
    url = "https://lab.example.org/join/?id=C1&k=KEY"
    await make_channel(client).post_call_card(
        channel_call_id=None, user_id="U1", conversation_id="C9", fallback_url=url
    )
    (kwargs,) = client.named("chat.postMessage")
    assert kwargs["channel"] == "C9"
    actions = kwargs["blocks"][1]
    assert actions["type"] == "actions"
    assert actions["elements"][0]["url"] == url
    assert not any(b["type"] == "call" for b in kwargs["blocks"])


async def test_card_fallback_needs_a_url() -> None:
    client = FakeWebClient()
    with pytest.raises(ChannelFailed):
        await make_channel(client).post_call_card(
            channel_call_id=None, user_id="U1", conversation_id="C9"
        )
    assert client.calls == []


@pytest.mark.parametrize("code", ["channel_not_found", "not_in_channel", "is_archived"])
async def test_card_post_failure_raises(code: str) -> None:
    client = FakeWebClient()
    client.push("chat.postMessage", slack_error(code))
    with pytest.raises(SlackFailure) as info:
        await make_channel(client).post_call_card(
            channel_call_id="R1", user_id="U1", conversation_id="G1"
        )
    assert info.value.slack_error == code


async def test_dm_open_failure_raises_and_posts_nothing() -> None:
    client = FakeWebClient()
    client.push("conversations.open", slack_error("user_not_found"))
    with pytest.raises(SlackFailure):
        await make_channel(client).post_call_card(
            channel_call_id="R1", user_id="U1", conversation_id=None
        )
    assert client.named("chat.postMessage") == []


HOSTILE = "<!channel> <@U123> &amp; <https://evil.example|click>"


def test_escape_mrkdwn() -> None:
    assert blocks.escape_mrkdwn("<!channel> <@U123> &amp;") == (
        "&lt;!channel&gt; &lt;@U123&gt; &amp;amp;"
    )
    assert "<" not in blocks.escape_mrkdwn(HOSTILE)
    assert ">" not in blocks.escape_mrkdwn(HOSTILE)


async def test_notify_escapes_hostile_text_and_opens_dm() -> None:
    client = FakeWebClient()
    await make_channel(client).notify(user_id="U1", conversation_id=None, text=HOSTILE)
    (kwargs,) = client.named("chat.postMessage")
    assert kwargs["channel"] == "D0LAN2Q65"
    assert "<" not in kwargs["text"] and ">" not in kwargs["text"]
    assert kwargs["text"].startswith("&lt;!channel&gt; &lt;@U123&gt; &amp;amp;")


async def test_notify_in_conversation() -> None:
    client = FakeWebClient()
    await make_channel(client).notify(user_id="U1", conversation_id="C5", text="salut\x07")
    assert client.named("chat.postMessage")[0] == {"channel": "C5", "text": "salut"}
    assert client.named("conversations.open") == []


# ---------------------------------------------------------------- participants and end


async def test_participants_calls() -> None:
    client = FakeWebClient()
    channel = make_channel(client)
    await channel.add_participant(channel_call_id="R1", user_id="U1")
    await channel.remove_participant(channel_call_id="R1", user_id="U1")
    assert client.named("calls.participants.add") == [{"id": "R1", "users": [{"slack_id": "U1"}]}]
    assert client.named("calls.participants.remove") == [
        {"id": "R1", "users": [{"slack_id": "U1"}]}
    ]


@pytest.mark.parametrize("code", ["inactive_call", "invalid_call_id"])
async def test_participants_idempotent_errors(code: str) -> None:
    client = FakeWebClient()
    client.push("calls.participants.add", slack_error(code))
    client.push("calls.participants.remove", slack_error(code))
    channel = make_channel(client)
    await channel.add_participant(channel_call_id="R1", user_id="U1")
    await channel.remove_participant(channel_call_id="R1", user_id="U1")


async def test_participants_ok_true_with_bad_users_is_a_no_op() -> None:
    client = FakeWebClient()
    client.push("calls.participants.add", {"ok": True, "error": "bad_users"})
    await make_channel(client).add_participant(channel_call_id="R1", user_id="U1")


async def test_participants_real_failure_raises_channel_failed() -> None:
    client = FakeWebClient()
    client.push("calls.participants.add", slack_error("ratelimited"))
    with pytest.raises(ChannelFailed):
        await make_channel(client).add_participant(channel_call_id="R1", user_id="U1")


async def test_end_call_sends_duration_and_is_idempotent() -> None:
    client = FakeWebClient()
    channel = make_channel(client)
    await channel.end_call(channel_call_id="R1", duration_s=125)
    assert client.named("calls.end") == [{"id": "R1", "duration": 125}]
    client.push("calls.end", slack_error("inactive_call"), slack_error("invalid_call_id"))
    await channel.end_call(channel_call_id="R1", duration_s=125)
    await channel.end_call(channel_call_id="R1", duration_s=-5)
    assert client.named("calls.end")[-1]["duration"] == 0


async def test_end_call_real_failure_raises() -> None:
    client = FakeWebClient()
    client.push("calls.end", slack_error("internal_error"))
    with pytest.raises(SlackFailure) as info:
        await make_channel(client).end_call(channel_call_id="R1", duration_s=1)
    assert info.value.retryable


# ---------------------------------------------------------------- connection lifecycle


async def test_start_connects_in_background_and_stop_is_idempotent() -> None:
    client = FakeWebClient()
    factory = HandlerFactory()
    channel = make_channel(client, handler_factory=factory)
    seen: list[tuple[Any, Any]] = []
    channel.add_handler_registrar(lambda app, calls: seen.append((app, calls)))
    calls = FakeCalls()
    assert (await channel.status()).detail == "idle"
    await channel.start(calls)  # type: ignore[arg-type]
    await channel.start(calls)  # type: ignore[arg-type]  # idempotent
    await wait_until(lambda: bool(factory.handlers) and factory.handlers[0].client.connected)
    await wait_until(lambda: channel._state == "connected")
    assert len(factory.handlers) == 1
    assert len(seen) == 1 and seen[0][1] is calls
    status = await channel.status()
    assert (status.name, status.connected, status.detail) == ("slack", True, "socket mode")
    await channel.stop()
    await channel.stop()
    assert factory.handlers[0].closed >= 1
    assert (await channel.status()).connected is False


async def test_start_retries_with_backoff_when_slack_is_down() -> None:
    client = FakeWebClient()
    client.push("auth.test", slack_error("service_unavailable"), slack_error("ratelimited"))
    sleeper = Sleeper()
    factory = HandlerFactory()
    channel = make_channel(client, handler_factory=factory, sleep=sleeper, backoff_s=(1, 2, 5))
    await channel.start(FakeCalls())  # type: ignore[arg-type]
    await wait_until(lambda: channel._state == "connected")
    assert sleeper.delays == [1, 2]
    await channel.stop()


async def test_start_never_raises_when_connection_fails_and_status_shows_error() -> None:
    client = FakeWebClient()
    client.defaults["auth.test"] = slack_error("invalid_auth")
    sleeper = Sleeper()
    channel = make_channel(client, sleep=sleeper, backoff_s=(1, 2, 5))
    await channel.start(FakeCalls())  # type: ignore[arg-type]
    await wait_until(lambda: len(sleeper.delays) >= 4)
    assert sleeper.delays[:4] == [1, 2, 5, 5]  # capped at the last backoff step
    status = await channel.status()
    assert status.connected is False
    assert status.detail == "error: invalid_auth"
    await channel.stop()


async def test_connect_timeout_is_bounded_and_retried() -> None:
    def hang(handler: Any) -> None:
        handler.hang = True

    factory = HandlerFactory([hang])
    sleeper = Sleeper()
    channel = make_channel(
        FakeWebClient(), handler_factory=factory, sleep=sleeper, connect_timeout_s=0.05
    )
    await channel.start(FakeCalls())  # type: ignore[arg-type]
    await wait_until(lambda: channel._state == "connected")
    assert len(factory.handlers) == 2
    assert factory.handlers[0].closed == 1  # the stuck attempt was closed
    assert sleeper.delays == [1.0]
    await channel.stop()


async def test_status_reflects_socket_loss_and_auth_errors() -> None:
    client = FakeWebClient()
    factory = HandlerFactory()
    now = [100.0]
    channel = make_channel(client, handler_factory=factory, clock=lambda: now[0])
    await channel.start(FakeCalls())  # type: ignore[arg-type]
    await wait_until(lambda: channel._state == "connected")
    assert (await channel.status()).connected is True
    factory.handlers[0].client.connected = False
    assert (await channel.status()).detail == "disconnected"
    factory.handlers[0].client.connected = True
    # auth.test is cached for 60 s, then re-checked
    auth_calls = len(client.named("auth.test"))
    await channel.status()
    assert len(client.named("auth.test")) == auth_calls
    now[0] += 61
    client.push("auth.test", slack_error("token_revoked"))
    status = await channel.status()
    assert (status.connected, status.detail) == (False, "error: token_revoked")
    await channel.stop()


async def test_status_never_raises() -> None:
    channel = make_channel(FakeWebClient(), handler_factory=HandlerFactory())
    await channel.start(FakeCalls())  # type: ignore[arg-type]
    await wait_until(lambda: channel._state == "connected")

    class Broken:
        class client:
            @staticmethod
            async def is_connected() -> bool:
                raise RuntimeError("leak " + fake_token())

    channel._handler = Broken()  # type: ignore[assignment]
    status = await channel.status()
    assert (status.connected, status.detail) == (False, "status_unavailable")
    channel._handler = None
    await channel.stop()


async def test_register_handlers_seam() -> None:
    channel = make_channel(FakeWebClient())
    got: list[Any] = []
    channel.add_handler_registrar(lambda app, calls: got.append(("a", app, calls)))
    channel.add_handler_registrar(lambda app, calls: got.append(("b", app, calls)))
    channel.register_handlers("APP", "CALLS")  # type: ignore[arg-type]
    assert got == [("a", "APP", "CALLS"), ("b", "APP", "CALLS")]


# ---------------------------------------------------------------- secrets


async def test_no_token_in_logs_exceptions_or_status() -> None:
    stream = io.StringIO()
    structlog.configure(
        logger_factory=structlog.PrintLoggerFactory(file=stream),
        processors=[structlog.processors.KeyValueRenderer()],
        cache_logger_on_first_use=False,
    )
    handler = logging.StreamHandler(stream)
    logging.getLogger().addHandler(handler)
    try:
        bot, app = fake_token(), fake_token("app")
        client = FakeWebClient()
        client.push("calls.add", slack_error("invalid_auth"))
        client.push("calls.end", ConnectionError(f"failed with {bot}"))
        client.defaults["auth.test"] = slack_error("token_revoked")
        channel = make_channel(client, bot_token=bot, app_token=app, sleep=Sleeper())
        collected: list[str] = []
        with pytest.raises(ChannelFailed) as info:
            await channel.register_call(
                call_id="C", join_url="https://x/j?k=SECRETKEY", title="t", user_id="U"
            )
        collected.append(repr(info.value) + str(info.value))
        with pytest.raises(ChannelFailed) as info:
            await channel.end_call(channel_call_id="R", duration_s=1)
        collected.append(repr(info.value) + str(info.value) + repr(info.value.__context__))
        await channel.start(FakeCalls())  # type: ignore[arg-type]
        await wait_until(lambda: channel._last_error is not None)
        status = await channel.status()
        collected.append(repr(status))
        await channel.stop()
        text = stream.getvalue() + "".join(collected)
        for secret in (bot, app, "SECRETKEY"):
            assert secret not in text
        assert "slack_api_failed" in stream.getvalue()
    finally:
        logging.getLogger().removeHandler(handler)
        structlog.reset_defaults()


async def test_stop_without_start_is_safe() -> None:
    await make_channel(FakeWebClient()).stop()
