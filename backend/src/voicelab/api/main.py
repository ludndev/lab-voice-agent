"""FastAPI application factory.

`app = create_app()` is deliberately not defined at import time: building the app reads the
settings (and fails on an invalid configuration). The only supported launch command is
`voicelab-api` (`run()`, also `make dev-api`): a raw `uvicorn` command would use uvicorn's
access log, which prints query strings (possible tokens).
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import structlog
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voicelab.api.errors import PROBLEM_MEDIA_TYPE, install_error_handlers
from voicelab.api.middleware import RequestLogMiddleware
from voicelab.api.ratelimit import JoinFailureLimits
from voicelab.api.registry import ROUTERS
from voicelab.api.static import mount_static
from voicelab.api.status import get_channel_status_provider
from voicelab.channels.slack import SlackChannel, register_slack_channel
from voicelab.channels.web import register_web_channel
from voicelab.core.channel_status import RegistryChannelStatuses
from voicelab.core.channels import ChannelRegistry
from voicelab.core.config import Settings, get_settings
from voicelab.core.db import create_engine, create_session_factory
from voicelab.core.logs import configure_logging
from voicelab.core.migrations import run_migrations
from voicelab.core.models import utcnow
from voicelab.core.seed import seed_defaults
from voicelab.core.services.calls import CallService
from voicelab.core.services.lifecycle import CallLifecycle, sweep_stale_calls
from voicelab.core.services.livekit import LiveKitRoomManager, RealLiveKitClient

API_VERSION = "0.1.0"
API_DESCRIPTION = (
    "API of the voice lab: agent profile, model providers and calls. "
    "Authenticate with `Authorization: Bearer <ADMIN_API_KEY>` on `/v1/*`. "
    "Errors are `application/problem+json` (RFC 9457) with a stable `code`."
)
CORS_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
CORS_HEADERS = ["Authorization", "Content-Type"]
# Readable by a page served from another origin (the join page shows the wait after a 429).
CORS_EXPOSED_HEADERS = ["Retry-After"]
SWEEP_TIMEOUT_S = 30.0

log = structlog.get_logger("voicelab.api")


def generate_operation_id(route: APIRoute) -> str:
    """Stable camelCase operationId from the handler name (`list_calls` -> `listCalls`)."""
    return re.sub(r"_([a-z0-9])", lambda m: m.group(1).upper(), route.name)


def _use_problem_media_type(app: FastAPI) -> None:
    """FastAPI documents `responses[..].model` under application/json: move ProblemDetail."""
    original = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            schema = original()
            for path_item in schema.get("paths", {}).values():
                for operation in path_item.values():
                    for response in operation.get("responses", {}).values():
                        content = response.get("content", {})
                        media = content.get("application/json")
                        if media and media.get("schema", {}).get("$ref", "").endswith(
                            "/ProblemDetail"
                        ):
                            response["content"] = {PROBLEM_MEDIA_TYPE: media}
        assert app.openapi_schema is not None
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]


async def _startup_sweep(
    session_factory: async_sessionmaker[AsyncSession],
    lifecycle: CallLifecycle,
    rooms: LiveKitRoomManager,
) -> None:
    try:
        async with asyncio.timeout(SWEEP_TIMEOUT_S):
            await sweep_stale_calls(session_factory, lifecycle, utcnow(), rooms=rooms)
    except Exception as exc:  # the sweep never takes the API down
        log.warning("startup_sweep_failed", error=type(exc).__name__)


async def _start_slack(app: FastAPI, slack: SlackChannel) -> None:
    """Start the Slack connection in the background. A failure never stops the API: the adapter
    retries with a backoff and the status route shows the state."""
    try:
        if slack.http_mode:
            app.state.slack_http = slack
        await slack.start(app.state.calls)
    except Exception as exc:
        log.warning("slack_start_failed", error=type(exc).__name__)


async def _stop_slack(slack: SlackChannel) -> None:
    try:
        async with asyncio.timeout(SWEEP_TIMEOUT_S):
            await slack.stop()
    except Exception as exc:
        log.warning("slack_stop_failed", error=type(exc).__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    if "*" in settings.cors_origins:
        raise ValueError("CORS_ORIGINS must list explicit origins: '*' is not allowed")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        url = settings.get_database_url()
        # Alembic's async env.py starts its own event loop: run it off this one.
        await asyncio.to_thread(run_migrations, url)
        engine = create_engine(url)
        session_factory = create_session_factory(engine)
        async with session_factory() as session:
            await seed_defaults(session)
        app.state.engine = engine
        app.state.session_factory = session_factory

        channels: ChannelRegistry | None = getattr(app.state, "channels", None)
        if channels is None:
            channels = ChannelRegistry(settings.app_env)
            register_web_channel(channels)
            app.state.channels = channels
        slack: SlackChannel | None = None
        if "slack" not in channels:
            slack = register_slack_channel(channels, settings)

        # LiveKit rooms, call lifecycle and startup sweep. Built here (not in create_app) so the
        # OpenAPI export and tests that never start the lifespan stay free of network and DB.
        rooms: LiveKitRoomManager | None = None
        lifecycle: CallLifecycle | None = None
        sweep_task: asyncio.Task[None] | None = None
        if settings.livekit_url and settings.livekit_api_key:
            rooms = LiveKitRoomManager(
                RealLiveKitClient(
                    settings.livekit_url,
                    settings.livekit_api_key,
                    settings.livekit_api_secret.get_secret_value(),
                ),
                session_factory,
                settings,
            )
            lifecycle = CallLifecycle(session_factory, channels, rooms)
            app.state.rooms = rooms
            app.state.lifecycle = lifecycle
            app.state.calls = CallService(
                session_factory, channels, settings, rooms=rooms, lifecycle=lifecycle
            )
            # Not awaited: a hung LiveKit must not delay the startup (the DB transitions are
            # fast; the slow side effects run in the lifecycle's own background tasks).
            sweep_task = asyncio.create_task(
                _startup_sweep(session_factory, lifecycle, rooms), name="startup-sweep"
            )
            app.state.sweep_task = sweep_task
            if slack is not None:
                await _start_slack(app, slack)
        log.info("api_started", app_env=settings.app_env)
        try:
            yield
        finally:
            if sweep_task is not None:
                sweep_task.cancel()
                await asyncio.gather(sweep_task, return_exceptions=True)
            if lifecycle is not None:
                await lifecycle.shutdown()
            if slack is not None:
                await _stop_slack(slack)
            if rooms is not None:
                await rooms.aclose()
            await engine.dispose()
            log.info("api_stopped")

    app = FastAPI(
        title="voicelab API",
        version=API_VERSION,
        description=API_DESCRIPTION,
        docs_url=None,  # the docs UI is Scalar at /scalar (T-023)
        redoc_url=None,
        openapi_url="/openapi.json",
        generate_unique_id_function=generate_operation_id,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.started_at = time.monotonic()
    app.state.clock = utcnow  # injectable in tests (join key expiry, event times)
    app.state.join_limits = JoinFailureLimits()
    configure_logging(settings.app_env)

    install_error_handlers(app)
    # Real channel states (T-040); tests override the dependency with their own provider.
    provider = RegistryChannelStatuses(lambda: getattr(app.state, "channels", None))
    app.dependency_overrides[get_channel_status_provider] = lambda: provider
    # Added first = innermost. CORS goes last so it is outermost and answers preflights itself.
    app.add_middleware(RequestLogMiddleware)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=CORS_METHODS,
            allow_headers=CORS_HEADERS,
            expose_headers=CORS_EXPOSED_HEADERS,
            allow_credentials=False,  # Bearer header, no cookies
        )

    for router in ROUTERS:
        app.include_router(router)
    mount_static(app, settings)  # catches every path: always after the routers
    _use_problem_media_type(app)
    return app


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, str(default))
    try:
        return int(raw)
    except ValueError:
        raise SystemExit(f"{name} must be an integer port number") from None


def _normalise_proxy(entry: str) -> str:
    """`172.18.0.1/16` -> `172.18.0.0/16`; a single address stays as is.

    The settings validator accepts CIDRs with host bits (`strict=False`) but uvicorn parses its
    allow-list strictly and would silently never trust such an entry.
    """
    network = ipaddress.ip_network(entry.strip(), strict=False)
    if network.num_addresses == 1:
        return str(network.network_address)
    return str(network)


def proxy_options(settings: Settings) -> dict[str, Any]:
    """uvicorn forwarded-header options: trust X-Forwarded-* only from `TRUSTED_PROXY_IPS`.

    uvicorn's own default trusts 127.0.0.1 and ::1, so a loopback client could choose the client
    address the API sees. Empty setting: `proxy_headers=False`, the peer address is used as is.
    """
    trusted = settings.trusted_proxy_ips
    if not trusted:
        return {"proxy_headers": False}
    return {
        "proxy_headers": True,
        "forwarded_allow_ips": ",".join(_normalise_proxy(e) for e in trusted),
    }


def run() -> None:
    """Console entry point (`voicelab-api`). `API_RELOAD=1` enables auto-reload (`make dev-api`)."""
    # log_config=None: our JSON logging replaces uvicorn's; access_log=False: the request
    # middleware already logs each request (uvicorn's would include the query string).
    uvicorn.run(
        "voicelab.api.main:create_app",
        factory=True,
        host=os.environ.get("API_HOST", "0.0.0.0"),  # noqa: S104 (container behind the proxy)
        port=_int_env("API_PORT", 8000),
        reload=os.environ.get("API_RELOAD") == "1",
        log_config=None,
        access_log=False,
        log_level="info",
        **proxy_options(get_settings()),
    )
