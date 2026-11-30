"""Slack adapter implementing `voicelab.channels.base.Channel` (T-040).

Calls API (`calls.add`, `calls.end`, participants), `call` block, DM opening, user search and the
Socket Mode (or HTTP) connection. All Slack imports of the project live in this package. Details,
error table and the doubts left by the Phase 0 spike: `docs/slack-adapter.md`.

Rules kept here: no token, URL with a join key or response body is ever logged or put in an
exception; every API call has a timeout and bounded SDK retries; a Slack outage never prevents
the API from starting (the connection is retried in the background with a backoff).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol

import structlog
from slack_bolt.async_app import AsyncApp
from slack_sdk.web.async_client import AsyncWebClient

from voicelab.channels.base import CallsPort, ChannelStatus, ChannelUser
from voicelab.channels.slack import blocks
from voicelab.channels.slack.client import (
    CALL_TIMEOUT_S,
    SlackApi,
    SlackFailure,
    build_web_client,
    error_code,
)
from voicelab.channels.slack.users import UserDirectory
from voicelab.core.errors import ChannelFailed

if TYPE_CHECKING:
    from starlette.requests import Request
    from starlette.responses import Response

    from voicelab.core.config import Settings

log = structlog.get_logger("voicelab.channels.slack")

NAME = "slack"
CREATED_BY_REQUESTER = "requester"

# calls.add refused because THIS app/token cannot create calls: the call is still joinable
# through the fallback button, so `register_call` returns None. Anything else is a failure
# (`ChannelFailed`).
FALLBACK_ERRORS = frozenset(
    {
        "not_allowed_token_type",
        "missing_scope",
        "no_permission",
        "not_authorized",
        "access_denied",
        "enterprise_is_restricted",
        "invalid_created_by",
    }
)
# Already-done situations of the best-effort methods: success for an idempotent call.
IDEMPOTENT_END_ERRORS = frozenset({"inactive_call", "invalid_call_id"})
IDEMPOTENT_PARTICIPANT_ERRORS = frozenset({"inactive_call", "invalid_call_id", "bad_users"})

AUTH_TTL_S = 60.0
CONNECT_TIMEOUT_S = 20.0
CLOSE_TIMEOUT_S = 5.0
BACKOFF_S = (1.0, 2.0, 5.0, 10.0, 30.0, 60.0)

HandlerRegistrar = Callable[[AsyncApp, CallsPort], None]
Sleep = Callable[[float], Awaitable[None]]


class SocketHandler(Protocol):
    """What the adapter needs from `AsyncSocketModeHandler` (faked in tests)."""

    client: Any

    async def connect_async(self) -> None: ...

    async def close_async(self) -> None: ...


class SlackChannel:
    name = NAME

    def __init__(
        self,
        *,
        bot_token: str,
        app_token: str = "",
        signing_secret: str = "",
        mode: str = "socket",
        created_by: str = CREATED_BY_REQUESTER,
        invite_user: bool = True,
        client: AsyncWebClient | None = None,
        app_factory: Callable[[AsyncWebClient], AsyncApp] | None = None,
        handler_factory: Callable[[AsyncApp, str], SocketHandler] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Sleep = asyncio.sleep,
        connect_timeout_s: float = CONNECT_TIMEOUT_S,
        backoff_s: tuple[float, ...] = BACKOFF_S,
        directory: UserDirectory | None = None,
        api_timeout_s: float = CALL_TIMEOUT_S,
    ) -> None:
        if mode not in ("socket", "http"):
            raise ValueError("mode must be 'socket' or 'http'")
        self._app_token = app_token
        self._signing_secret = signing_secret
        self._mode = mode
        self._created_by = created_by
        self._invite_user = invite_user
        self._client = client or build_web_client(bot_token)
        self._api = SlackApi(self._client, timeout_s=api_timeout_s)
        self._directory = directory or UserDirectory(self._api, clock=clock)
        self._app_factory = app_factory or self._default_app_factory
        self._handler_factory = handler_factory or _default_handler_factory
        self._clock = clock
        self._sleep = sleep
        self._connect_timeout_s = connect_timeout_s
        self._backoff_s = backoff_s
        self._registrars: list[HandlerRegistrar] = []
        self._calls: CallsPort | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._app: AsyncApp | None = None
        self._handler: SocketHandler | None = None
        self._http_handler: Any = None
        self._state = "idle"  # idle | connecting | connected | stopped
        self._last_error: str | None = None
        self._auth_checked_at: float | None = None
        self._auth_error: str | None = None

    @classmethod
    def from_settings(cls, settings: Settings, **kwargs: Any) -> SlackChannel:
        return cls(
            bot_token=settings.slack_bot_token.get_secret_value(),
            app_token=settings.slack_app_token.get_secret_value(),
            signing_secret=settings.slack_signing_secret.get_secret_value(),
            mode=settings.slack_mode,
            created_by=settings.slack_call_created_by,
            invite_user=settings.slack_call_invite_user,
            **kwargs,
        )

    # ------------------------------------------------------------------ lifecycle

    def add_handler_registrar(self, registrar: HandlerRegistrar) -> None:
        """Hook for the handlers of T-041 (`/callme`, `call_rejected`): called with each new Bolt
        app and the calls port, before the app starts receiving."""
        self._registrars.append(registrar)

    def register_handlers(self, app: AsyncApp, calls: CallsPort) -> None:
        for registrar in self._registrars:
            registrar(app, calls)

    def _default_app_factory(self, client: AsyncWebClient) -> AsyncApp:
        # In HTTP mode the signing secret makes Bolt verify every request signature (never
        # disabled). Authorisation uses the bot token of the client (lazy auth.test).
        if self._mode == "http":
            return AsyncApp(client=client, signing_secret=self._signing_secret)
        return AsyncApp(client=client)

    async def start(self, calls: CallsPort) -> None:
        """Non-blocking and idempotent: a background task connects (with a backoff on failure)."""
        if self._task is not None and not self._task.done():
            return
        self._calls = calls
        self._stop_event = asyncio.Event()
        self._state = "connecting"
        self._last_error = None
        self._task = asyncio.create_task(self._run(), name="slack-connection")

    async def stop(self) -> None:
        self._stop_event.set()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self._close_handler()
        self._state = "stopped"

    async def _run(self) -> None:
        attempt = 0
        while not self._stop_event.is_set():
            try:
                await self._open()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._last_error = error_code(exc)
                self._state = "connecting"
                delay = self._backoff_s[min(attempt, len(self._backoff_s) - 1)]
                attempt += 1
                log.warning("slack_connect_failed", error=self._last_error, retry_in_s=delay)
                await self._close_handler()
                await self._sleep(delay)
                continue
            self._last_error = None
            self._state = "connected"
            log.info("slack_connected", mode=self._mode)
            await self._stop_event.wait()
            return

    async def _open(self) -> None:
        assert self._calls is not None
        await self._check_auth(force=True)
        app = self._app_factory(self._client)
        self.register_handlers(app, self._calls)
        self._app = app
        if self._mode == "http":
            from voicelab.channels.slack.http import make_http_handler

            self._http_handler = make_http_handler(app)
            return
        handler = self._handler_factory(app, self._app_token)
        self._handler = handler
        # connect_async retries forever on a bad app token: bound it.
        timed_out = False
        try:
            async with asyncio.timeout(self._connect_timeout_s):
                await handler.connect_async()
        except TimeoutError:
            timed_out = True
        if timed_out:
            raise SlackFailure("connect_timeout")

    async def _close_handler(self) -> None:
        handler, self._handler = self._handler, None
        self._http_handler = None
        if handler is None:
            return
        try:
            async with asyncio.timeout(CLOSE_TIMEOUT_S):
                await handler.close_async()
        except Exception as exc:
            log.warning("slack_close_failed", error=error_code(exc))

    async def handle_http(self, request: Request) -> Response:
        """`POST /slack/events` in HTTP mode: Bolt verifies the signature, then dispatches."""
        handler = self._http_handler
        if handler is None:
            raise SlackFailure("not_connected")
        return await handler.handle(request)

    @property
    def http_mode(self) -> bool:
        return self._mode == "http"

    # ------------------------------------------------------------------ status

    async def _check_auth(self, *, force: bool = False) -> None:
        """Cached `auth.test` (60 s). Raises `SlackFailure` and remembers the error code."""
        now = self._clock()
        if (
            not force
            and self._auth_checked_at is not None
            and now - self._auth_checked_at < AUTH_TTL_S
        ):
            if self._auth_error:
                raise SlackFailure(self._auth_error)
            return
        try:
            await self._api.call("auth.test", self._client.auth_test)
        except SlackFailure as exc:
            self._auth_checked_at, self._auth_error = now, exc.slack_error
            raise
        self._auth_checked_at, self._auth_error = now, None

    async def status(self) -> ChannelStatus:
        """Never raises, never carries a secret (detail is a short state or an error code)."""
        try:
            if self._state in ("idle", "stopped"):
                return ChannelStatus(NAME, False, self._state)
            if self._state != "connected":
                detail = f"error: {self._last_error}" if self._last_error else "connecting"
                return ChannelStatus(NAME, False, detail)
            if self._mode == "socket":
                handler = self._handler
                if handler is None or not await handler.client.is_connected():
                    return ChannelStatus(NAME, False, "disconnected")
            try:
                await self._check_auth()
            except SlackFailure as exc:
                return ChannelStatus(NAME, False, f"error: {exc.slack_error}")
            return ChannelStatus(NAME, True, f"{self._mode} mode")
        except Exception as exc:
            log.warning("slack_status_failed", error=error_code(exc))
            return ChannelStatus(NAME, False, "status_unavailable")

    # ------------------------------------------------------------------ calls

    def _creator(self, user_id: str) -> str:
        return user_id if self._created_by == CREATED_BY_REQUESTER else self._created_by

    async def register_call(
        self, *, call_id: str, join_url: str, title: str, user_id: str
    ) -> str | None:
        """`calls.add`. Returns the Slack call id; None when Slack cannot create the call for this
        app (`FALLBACK_ERRORS`: the caller posts the fallback button); `SlackFailure` otherwise."""
        params: dict[str, Any] = {
            "external_unique_id": call_id,
            "join_url": join_url,
            "title": blocks.call_title(title),
            "created_by": self._creator(user_id),
        }
        if self._invite_user:
            params["users"] = [{"slack_id": user_id}]
        try:
            data = await self._api.call("calls.add", self._client.calls_add, **params)
        except SlackFailure as exc:
            if exc.slack_error in FALLBACK_ERRORS:
                log.warning("slack_calls_add_unavailable", error=exc.slack_error, call_id=call_id)
                return None
            raise
        call = data.get("call")
        slack_id = call.get("id") if isinstance(call, dict) else None
        if not isinstance(slack_id, str) or not slack_id:
            raise SlackFailure("invalid_response")
        return slack_id

    async def _open_dm(self, user_id: str) -> str:
        data = await self._api.call(
            "conversations.open", self._client.conversations_open, users=user_id
        )
        channel = data.get("channel")
        channel_id = channel.get("id") if isinstance(channel, dict) else None
        if not isinstance(channel_id, str) or not channel_id:
            raise SlackFailure("invalid_response")
        return channel_id

    async def post_call_card(
        self,
        *,
        channel_call_id: str | None,
        user_id: str,
        conversation_id: str | None,
        fallback_url: str | None = None,
    ) -> None:
        """The `call` block, or a message with a join button when there is no Slack call. In a
        channel the app cannot post to, `chat.postMessage` fails and so does this method; the
        `/callme` handler (T-041) answers in_channel instead."""
        if channel_call_id is None and not fallback_url:
            raise ChannelFailed("slack error: missing_fallback_url")
        target = conversation_id or await self._open_dm(user_id)
        if channel_call_id is not None:
            message_blocks: list[dict[str, Any]] = [blocks.call_block(channel_call_id)]
        else:
            assert fallback_url is not None
            message_blocks = blocks.fallback_blocks(fallback_url)
        await self._api.call(
            "chat.postMessage",
            self._client.chat_postMessage,
            channel=target,
            blocks=message_blocks,
            text=blocks.CARD_TEXT,
        )

    async def add_participant(self, *, channel_call_id: str, user_id: str) -> None:
        await self._participants(
            "calls.participants.add", self._client.calls_participants_add, channel_call_id, user_id
        )

    async def remove_participant(self, *, channel_call_id: str, user_id: str) -> None:
        await self._participants(
            "calls.participants.remove",
            self._client.calls_participants_remove,
            channel_call_id,
            user_id,
        )

    async def _participants(
        self, method: str, fn: Callable[..., Awaitable[Any]], call_id: str, user_id: str
    ) -> None:
        try:
            data = await self._api.call(method, fn, id=call_id, users=[{"slack_id": user_id}])
        except SlackFailure as exc:
            if exc.slack_error in IDEMPOTENT_PARTICIPANT_ERRORS:
                return
            raise
        # Documented oddity: `ok: true` together with `error: bad_users` (already in/not in).
        if data.get("error") and data["error"] not in IDEMPOTENT_PARTICIPANT_ERRORS:
            raise SlackFailure("unexpected_response")

    async def end_call(self, *, channel_call_id: str, duration_s: int) -> None:
        """`calls.end` with the duration in seconds. Ending an ended or unknown call is a no-op."""
        try:
            await self._api.call(
                "calls.end",
                self._client.calls_end,
                id=channel_call_id,
                duration=max(0, int(duration_s)),
            )
        except SlackFailure as exc:
            if exc.slack_error in IDEMPOTENT_END_ERRORS:
                return
            raise

    async def notify(self, *, user_id: str, conversation_id: str | None, text: str) -> None:
        """Plain notification. The text is escaped: it can never mention or link anything."""
        target = conversation_id or await self._open_dm(user_id)
        safe = blocks.escape_mrkdwn(blocks.clean_text(text))
        await self._api.call(
            "chat.postMessage", self._client.chat_postMessage, channel=target, text=safe or "."
        )

    async def search_users(self, query: str, limit: int = 10) -> list[ChannelUser]:
        return await self._directory.search(query, limit)


def _default_handler_factory(app: AsyncApp, app_token: str) -> SocketHandler:
    from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler

    return AsyncSocketModeHandler(app, app_token)
