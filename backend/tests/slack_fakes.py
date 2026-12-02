"""Offline fakes for the Slack adapter tests: a recording `AsyncWebClient`, a socket handler and a
Bolt app stand-in, plus the Slack payload fixtures the adapter reads. No network, no real token."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

from slack_bolt.async_app import AsyncApp
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

from voicelab.channels.slack import SlackChannel
from voicelab.channels.slack.adapter import SocketHandler


def fake_token(kind: str = "bot") -> str:
    """Token-shaped string built at runtime (no literal for the secret scanners)."""
    prefix = "xox" + "b-" if kind == "bot" else "xap" + "p-"
    return prefix + "1234567890-abcdefghijklmnop"


class FakeResponse(dict[str, Any]):
    """What `SlackApiError.response` is in the SDK: a mapping with a status code and headers."""

    def __init__(self, error: str, status: int, headers: dict[str, str]) -> None:
        super().__init__({"ok": False, "error": error})
        self.status_code = status
        self.headers = headers


def slack_error(
    code: str, status: int = 200, headers: dict[str, str] | None = None
) -> SlackApiError:
    return SlackApiError(
        message=f"The request to the Slack API failed ({code})",
        response=FakeResponse(code, status, headers or {}),
    )


# ---- payload fixtures (shapes taken from the Slack method reference pages) --------------

CALLS_ADD_OK = {
    "ok": True,
    "call": {
        "id": "R0E69JAIF",
        "date_start": 1562002086,
        "external_unique_id": "CALL1",
        "join_url": "https://lab.example.org/join/?id=CALL1",
        "title": "Voicelab",
        "users": [{"slack_id": "U0MQG83FD"}],
    },
}
CONVERSATIONS_OPEN_OK = {"ok": True, "channel": {"id": "D0LAN2Q65"}}
POST_MESSAGE_OK = {"ok": True, "channel": "D0LAN2Q65", "ts": "1503435956.000247"}
AUTH_TEST_OK = {
    "ok": True,
    "url": "https://lab.slack.com/",
    "team": "Lab",
    "team_id": "T0001",
    "user": "voicelab",
    "user_id": "U0BOT",
    "bot_id": "B0BOT",
}


def member(
    uid: str,
    name: str,
    *,
    real_name: str | None = None,
    display_name: str = "",
    email: str | None = None,
    deleted: bool = False,
    is_bot: bool = False,
    image: str | None = None,
) -> dict[str, Any]:
    profile: dict[str, Any] = {"display_name": display_name, "real_name": real_name or name}
    if email:
        profile["email"] = email
    if image:
        profile["image_72"] = image
    return {
        "id": uid,
        "team_id": "T0001",
        "name": name,
        "real_name": real_name or name,
        "deleted": deleted,
        "is_bot": is_bot,
        "profile": profile,
    }


def users_page(members: list[dict[str, Any]], next_cursor: str = "") -> dict[str, Any]:
    return {"ok": True, "members": members, "response_metadata": {"next_cursor": next_cursor}}


METHODS = {
    "calls.add": "calls_add",
    "calls.end": "calls_end",
    "calls.participants.add": "calls_participants_add",
    "calls.participants.remove": "calls_participants_remove",
    "conversations.open": "conversations_open",
    "chat.postMessage": "chat_postMessage",
    "users.list": "users_list",
    "auth.test": "auth_test",
}


ATTR_TO_METHOD = {attr: method for method, attr in METHODS.items()}


class FakeWebClient:
    """Records every call as (method, kwargs). Per-method queue of responses or exceptions, then
    a default; `delay` makes a method sleep (timeout tests)."""

    token = fake_token()

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.queue: dict[str, list[Any]] = {}
        self.defaults: dict[str, Any] = {
            "calls.add": CALLS_ADD_OK,
            "calls.end": {"ok": True},
            "calls.participants.add": {"ok": True},
            "calls.participants.remove": {"ok": True},
            "conversations.open": CONVERSATIONS_OPEN_OK,
            "chat.postMessage": POST_MESSAGE_OK,
            "users.list": users_page([]),
            "auth.test": AUTH_TEST_OK,
        }
        self.delay: dict[str, float] = {}

    def push(self, method: str, *items: Any) -> None:
        self.queue.setdefault(method, []).extend(items)

    def named(self, method: str) -> list[dict[str, Any]]:
        return [kw for name, kw in self.calls if name == method]

    async def _do(self, method: str, kwargs: dict[str, Any]) -> Any:
        self.calls.append((method, kwargs))
        if method in self.delay:
            await asyncio.sleep(self.delay[method])
        queued = self.queue.get(method)
        item = queued.pop(0) if queued else self.defaults[method]
        if isinstance(item, BaseException):
            raise item
        return item

    def __getattr__(self, attr: str) -> Callable[..., Any]:
        method = ATTR_TO_METHOD.get(attr)
        if method is None:
            raise AttributeError(attr)

        async def call(**kwargs: Any) -> Any:
            return await self._do(method, kwargs)

        return call


class FakeSocketClient:
    def __init__(self) -> None:
        self.connected = False

    async def is_connected(self) -> bool:
        return self.connected


class FakeSocketHandler:
    """Stands in for `AsyncSocketModeHandler`. `connect_error` raises, `hang` never returns."""

    def __init__(self, app: Any, app_token: str) -> None:
        self.app = app
        self.app_token = app_token
        self.client = FakeSocketClient()
        self.connect_calls = 0
        self.closed = 0
        self.connect_error: BaseException | None = None
        self.hang = False

    async def connect_async(self) -> None:
        self.connect_calls += 1
        if self.hang:
            await asyncio.Event().wait()
        if self.connect_error is not None:
            raise self.connect_error
        self.client.connected = True

    async def close_async(self) -> None:
        self.closed += 1
        self.client.connected = False


class HandlerFactory:
    """Creates a `FakeSocketHandler` per attempt, applying `plan` (a list of per-attempt setup
    callables) so tests can make the first attempts fail."""

    def __init__(self, plan: list[Callable[[FakeSocketHandler], None]] | None = None) -> None:
        self.plan = list(plan or [])
        self.handlers: list[FakeSocketHandler] = []

    def __call__(self, app: AsyncApp, app_token: str) -> SocketHandler:
        handler = FakeSocketHandler(app, app_token)
        if self.plan:
            self.plan.pop(0)(handler)
        self.handlers.append(handler)
        return handler


class FakeCalls:
    """`CallsPort` stand-in: only what the adapter passes to the handler registrars."""

    def is_user_allowed(self, *, channel: str, user_id: str) -> bool:
        return True


class Sleeper:
    """Records the backoff delays and returns at once."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)
        await asyncio.sleep(0.001)


def make_channel(client: FakeWebClient | None = None, **kwargs: Any) -> SlackChannel:
    """A `SlackChannel` wired to fakes. Pass `handler_factory=HandlerFactory()` for socket tests."""
    fake = client or FakeWebClient()
    kwargs.setdefault("bot_token", fake_token())
    kwargs.setdefault("app_token", fake_token("app"))
    kwargs.setdefault("app_factory", lambda _client: cast(AsyncApp, SimpleNamespace(name="app")))
    return SlackChannel(client=cast(AsyncWebClient, fake), **kwargs)


async def wait_until(predicate: Callable[[], bool]) -> None:
    async with asyncio.timeout(3.0):
        while not predicate():  # noqa: ASYNC110 (polling a flag set by a background task)
            await asyncio.sleep(0.001)
