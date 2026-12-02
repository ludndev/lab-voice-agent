"""Thin, safe layer over `AsyncWebClient`: retries, timeouts and error mapping.

Every Slack API call of the adapter goes through `SlackApi.call`. A failure is reduced to a
`SlackFailure` (a `ChannelFailed`) whose message only holds a sanitised Slack error code: never
a token, a URL or a response body.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp
import structlog
from slack_sdk.errors import SlackApiError, SlackClientError
from slack_sdk.http_retry.builtin_async_handlers import (
    AsyncConnectionErrorRetryHandler,
    AsyncRateLimitErrorRetryHandler,
)
from slack_sdk.web.async_client import AsyncWebClient

from voicelab.core.errors import ChannelFailed

log = structlog.get_logger("voicelab.channels.slack")

# Per HTTP request (connect + read). Retries and Retry-After sleeps come on top, bounded below.
HTTP_TIMEOUT_S = 5
# Hard bound of one adapter API call including SDK retries. The core gives register_call 10 s.
CALL_TIMEOUT_S = 8.0
# Retries per request: one initial attempt + this many (429 honours Retry-After; connection reset).
MAX_RETRIES = 2

# Errors that are worth retrying later: the platform is busy or down, not misconfigured.
RETRYABLE_ERRORS = frozenset(
    {
        "ratelimited",
        "rate_limited",
        "internal_error",
        "fatal_error",
        "service_unavailable",
        "request_timeout",
        "timeout",
        "connection_error",
        "http_error",
    }
)
_CODE_PATTERN = re.compile(r"[^a-z0-9_]")


class SlackFailure(ChannelFailed):
    """A Slack call failed. `slack_error` is a short sanitised code (`ratelimited`, `timeout`)."""

    def __init__(self, slack_error: str) -> None:
        super().__init__(f"slack error: {slack_error}", retryable=slack_error in RETRYABLE_ERRORS)
        self.slack_error = slack_error


def build_web_client(token: str, *, base_url: str | None = None) -> AsyncWebClient:
    """`AsyncWebClient` with bounded SDK retries: 429 (Retry-After honoured) and connection
    resets, `MAX_RETRIES` each. `base_url` is for tests (a local server)."""
    kwargs: dict[str, Any] = {}
    if base_url:
        kwargs["base_url"] = base_url
    return AsyncWebClient(
        token=token,
        timeout=HTTP_TIMEOUT_S,
        retry_handlers=[
            AsyncRateLimitErrorRetryHandler(max_retry_count=MAX_RETRIES),
            AsyncConnectionErrorRetryHandler(max_retry_count=MAX_RETRIES),
        ],
        **kwargs,
    )


def error_code(exc: BaseException) -> str:
    """A safe, short code for any exception raised by a Slack call."""
    if isinstance(exc, SlackFailure):
        return exc.slack_error
    if isinstance(exc, SlackApiError):
        try:  # a non-JSON body (proxy page, outage) leaves `response.data` a string
            raw = exc.response.get("error")
        except Exception:
            raw = None
        if isinstance(raw, str) and raw:
            return _CODE_PATTERN.sub("_", raw.lower())[:64]
        status = getattr(exc.response, "status_code", None)
        return "ratelimited" if status == 429 else "http_error"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, aiohttp.ClientError):
        return "connection_error"
    if isinstance(exc, SlackClientError):
        return "client_error"
    return "unexpected_error"


def payload(response: Any) -> dict[str, Any]:
    """Body of a Slack response (`.data` on the real SDK response, the dict itself in fakes)."""
    data = getattr(response, "data", response)
    return data if isinstance(data, dict) else {}


class SlackApi:
    """Runs one Slack method with a timeout and maps every failure to `SlackFailure`."""

    def __init__(self, client: AsyncWebClient, *, timeout_s: float = CALL_TIMEOUT_S) -> None:
        self.client = client
        self.timeout_s = timeout_s

    async def call(
        self, method: str, fn: Callable[..., Awaitable[Any]], **kwargs: Any
    ) -> dict[str, Any]:
        """Returns the response body. `ok: true` with an `error` key (documented for
        `calls.participants.*`) is returned as is: the caller decides."""
        failure: str | None = None
        response: Any = None
        try:
            async with asyncio.timeout(self.timeout_s):
                response = await fn(**kwargs)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failure = error_code(exc)
        if failure is not None:
            # Raised outside the `except` block: no `__context__` keeps the original exception
            # (its message could hold request details) alive in the new one.
            log.warning("slack_api_failed", method=method, error=failure)
            raise SlackFailure(failure)
        return payload(response)
