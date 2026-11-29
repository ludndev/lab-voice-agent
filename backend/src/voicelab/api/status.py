"""`GET /v1/status`: API, database, LiveKit, channels and last provider tests."""

from __future__ import annotations

import asyncio
import time
from typing import Annotated

import structlog
from fastapi import Depends, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from voicelab.api.auth import v1_router
from voicelab.api.deps import AppSettings, DbSession
from voicelab.api.health import CHECK_TIMEOUT_S, LiveKitProbe, get_livekit_probe
from voicelab.core.channel_status import ChannelStatus, ChannelStatusProvider, NoChannels
from voicelab.core.models import ProviderConfig, ProviderKind
from voicelab.core.providers.results import ProviderTestResult, parse_last_test

router = v1_router(tags=["status"])
log = structlog.get_logger("voicelab.api.status")


def get_channel_status_provider() -> ChannelStatusProvider:
    """Dependency overridden by the channel adapter (T-040). No adapter yet: no channels."""
    return NoChannels()


class ApiStatus(BaseModel):
    version: str
    uptime_s: int
    database_ok: bool


class LiveKitStatus(BaseModel):
    reachable: bool


class ProviderStatus(BaseModel):
    kind: ProviderKind
    key_present: bool
    last_test: ProviderTestResult | None


class StatusResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "api": {"version": "0.1.0", "uptime_s": 3600, "database_ok": True},
                    "livekit": {"reachable": True},
                    "channels": [{"name": "slack", "connected": True, "detail": "socket mode"}],
                    "providers": [
                        {
                            "kind": "llm",
                            "key_present": True,
                            "last_test": {
                                "ok": True,
                                "latency_ms": 420,
                                "at": "2026-01-01T10:00:00Z",
                                "error": None,
                            },
                        },
                        {"kind": "stt", "key_present": False, "last_test": None},
                        {"kind": "tts", "key_present": False, "last_test": None},
                    ],
                }
            ]
        }
    )

    api: ApiStatus
    livekit: LiveKitStatus
    channels: list[ChannelStatus]
    providers: list[ProviderStatus]


@router.get(
    "/status",
    operation_id="getStatus",
    summary="Overall status",
    response_model=StatusResponse,
)
async def get_status(
    request: Request,
    settings: AppSettings,
    session: DbSession,
    probe: Annotated[LiveKitProbe, Depends(get_livekit_probe)],
    channels: Annotated[ChannelStatusProvider, Depends(get_channel_status_provider)],
) -> StatusResponse:
    """Always answers 200: a failing dependency is reported in the body. Never returns a URL
    or a key."""

    async def check_database() -> None:
        await session.execute(text("SELECT 1"))

    async def check_livekit() -> None:
        await probe(settings.livekit_url)

    async def list_channels() -> list[ChannelStatus]:
        return await channels.statuses()

    db, lk, chans = await asyncio.gather(
        asyncio.wait_for(check_database(), CHECK_TIMEOUT_S),
        asyncio.wait_for(check_livekit(), CHECK_TIMEOUT_S),
        asyncio.wait_for(list_channels(), CHECK_TIMEOUT_S),
        return_exceptions=True,
    )
    # Exception class only: messages may embed URLs or credentials.
    for name, result in (("database", db), ("livekit", lk), ("channels", chans)):
        if isinstance(result, BaseException):
            log.warning("status_check_failed", check=name, error=type(result).__name__)
    database_ok = not isinstance(db, BaseException)

    rows: dict[str, ProviderConfig] = {}
    if database_ok:
        try:
            for kind in ProviderKind:
                row = await session.get(ProviderConfig, kind.value)
                if row is not None:
                    rows[kind.value] = row
        except Exception as exc:
            log.warning("status_check_failed", check="providers", error=type(exc).__name__)

    started = getattr(request.app.state, "started_at", None)
    uptime = int(time.monotonic() - started) if started is not None else 0
    channel_list = (
        [ChannelStatus(name="channels", connected=None, detail="status_unavailable")]
        if isinstance(chans, BaseException)
        else chans
    )
    return StatusResponse(
        api=ApiStatus(version=request.app.version, uptime_s=uptime, database_ok=database_ok),
        livekit=LiveKitStatus(reachable=not isinstance(lk, BaseException)),
        channels=channel_list,
        providers=[
            ProviderStatus(
                kind=kind,
                key_present=settings.provider_key_present(kind.value),
                last_test=parse_last_test(rows[kind.value].last_test)
                if kind.value in rows
                else None,
            )
            for kind in ProviderKind
        ],
    )
