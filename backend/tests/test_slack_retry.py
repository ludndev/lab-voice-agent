"""SDK retry handlers against a local fake Slack server (loopback only, no external network):
429 with Retry-After is retried a bounded number of times; the adapter maps what is left."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from slack_sdk.http_retry.builtin_async_handlers import (
    AsyncConnectionErrorRetryHandler,
    AsyncRateLimitErrorRetryHandler,
)

from slack_fakes import fake_token
from voicelab.channels.slack import SlackChannel
from voicelab.channels.slack.client import MAX_RETRIES, SlackFailure, build_web_client


class FakeSlackServer:
    def __init__(self, responses: list[tuple[int, dict[str, Any], dict[str, str]]]) -> None:
        self.responses = list(responses)
        self.hits = 0
        self.last_auth: str | None = None

    async def handle(self, request: web.Request) -> web.Response:
        self.hits += 1
        self.last_auth = request.headers.get("Authorization")
        status, body, headers = self.responses.pop(0) if self.responses else self.fallback()
        return web.Response(
            status=status, text=json.dumps(body), content_type="application/json", headers=headers
        )

    def fallback(self) -> tuple[int, dict[str, Any], dict[str, str]]:
        return (200, {"ok": True, "call": {"id": "R1"}}, {})


RATE_LIMITED = (429, {"ok": False, "error": "ratelimited"}, {"Retry-After": "0"})
OK = (200, {"ok": True, "call": {"id": "R9"}}, {})


async def serve(
    responses: list[tuple[int, dict[str, Any], dict[str, str]]],
) -> AsyncIterator[tuple[FakeSlackServer, str]]:
    fake = FakeSlackServer(responses)
    app = web.Application()
    app.router.add_post("/api/{method}", fake.handle)
    server = TestServer(app)
    await server.start_server()
    try:
        yield fake, str(server.make_url("/api/"))
    finally:
        await server.close()


@pytest.fixture
async def ok_after_two_429() -> AsyncIterator[tuple[FakeSlackServer, str]]:
    async for item in serve([RATE_LIMITED, RATE_LIMITED, OK]):
        yield item


@pytest.fixture
async def always_429() -> AsyncIterator[tuple[FakeSlackServer, str]]:
    async for item in serve([RATE_LIMITED] * 10):
        yield item


@pytest.fixture(autouse=True)
def no_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The SDK reads proxy variables from the environment: the loopback server needs none."""
    for name in (
        "HTTP_PROXY",
        "http_proxy",
        "HTTPS_PROXY",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
    ):
        monkeypatch.delenv(name, raising=False)


def channel_for(base_url: str) -> SlackChannel:
    token = fake_token()
    return SlackChannel(bot_token=token, client=build_web_client(token, base_url=base_url))


def test_client_is_built_with_bounded_retry_handlers() -> None:
    client = build_web_client(fake_token())
    kinds = {type(h): h.max_retry_count for h in client.retry_handlers}
    assert kinds[AsyncRateLimitErrorRetryHandler] == MAX_RETRIES
    assert kinds[AsyncConnectionErrorRetryHandler] == MAX_RETRIES
    assert 1 <= MAX_RETRIES <= 3


async def test_429_with_retry_after_is_retried_then_succeeds(
    ok_after_two_429: tuple[FakeSlackServer, str],
) -> None:
    fake, url = ok_after_two_429
    slack_id = await channel_for(url).register_call(
        call_id="C1", join_url="https://x/j", title="t", user_id="U1"
    )
    assert slack_id == "R9"
    assert fake.hits == 3
    assert fake.last_auth == f"Bearer {fake_token()}"


async def test_429_retries_are_bounded(always_429: tuple[FakeSlackServer, str]) -> None:
    fake, url = always_429
    with pytest.raises(SlackFailure) as info:
        await channel_for(url).register_call(
            call_id="C1", join_url="https://x/j", title="t", user_id="U1"
        )
    assert info.value.slack_error == "ratelimited"
    assert info.value.retryable
    assert fake.hits == 1 + MAX_RETRIES
    assert str(info.value) == "slack error: ratelimited"


async def test_retry_after_longer_than_the_call_budget_fails_within_the_timeout() -> None:
    token = fake_token()
    async for fake, url in serve(
        [(429, {"ok": False, "error": "ratelimited"}, {"Retry-After": "30"})]
    ):
        channel = SlackChannel(
            bot_token=token,
            client=build_web_client(token, base_url=url),
            api_timeout_s=0.3,
        )
        with pytest.raises(SlackFailure) as info:
            await channel.register_call(call_id="C", join_url="u", title="t", user_id="U")
        assert info.value.slack_error == "timeout"
        assert fake.hits == 1
