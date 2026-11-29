"""Request middleware: `request_id` binding and one access log line per request.

Pure ASGI (not `BaseHTTPMiddleware`) so that contextvars bound here reach the route handlers.
"""

from __future__ import annotations

import asyncio
import time
import uuid

import structlog
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from voicelab.api.errors import ErrorCode, problem_response

log = structlog.get_logger("voicelab.api.request")

REQUEST_ID_HEADER = "X-Request-ID"


class RequestLogMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid.uuid4().hex
        # Clear a stale context at the start; the request_id binding is reset in `finally`
        # so callers that share one context across requests (ASGITransport) keep no stale id.
        structlog.contextvars.clear_contextvars()
        tokens = structlog.contextvars.bind_contextvars(request_id=request_id)
        status = 500
        failed = False
        response_started = False
        started = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except asyncio.CancelledError:
            if not response_started:
                status = 499  # client closed the request
            raise
        except Exception as exc:
            # Handled here, inside CORS and with request_id still bound: Starlette's own
            # 500 handler runs outermost, after this context is gone (no request_id, no
            # X-Request-ID, no CORS headers). The traceback goes to the (redacted) logs only.
            log.error("unhandled_exception", exc_info=exc)
            failed = True
            if response_started:
                # The client already got `status`: keep it in the access log, flag the error.
                raise  # too late to send a problem: let the server close the connection
            status = 500
            response = problem_response(
                Request(scope), 500, ErrorCode.INTERNAL_ERROR, "Internal server error."
            )
            await response(scope, receive, send_wrapper)
        finally:
            # `path` only: the query string can carry secrets.
            log.info(
                "http_request",
                method=scope["method"],
                path=scope["path"],
                status=status,
                error=failed,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            structlog.contextvars.reset_contextvars(**tokens)
