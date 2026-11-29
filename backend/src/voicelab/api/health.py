"""`/healthz` (process alive) and `/readyz` (database and LiveKit reachable). No authentication."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal

import httpx
import structlog
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from voicelab.api.deps import AppSettings, DbSession

router = APIRouter(tags=["health"])
log = structlog.get_logger("voicelab.api.health")

LIVEKIT_PROBE_TIMEOUT_S = 2.0
CHECK_TIMEOUT_S = 2.0  # per dependency; a hung database must not hang the probe

LiveKitProbe = Callable[[str], Awaitable[None]]


class HealthResponse(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{"status": "ok"}]})

    status: Literal["ok"]


class ReadyChecks(BaseModel):
    database: Literal["ok", "fail"]
    livekit: Literal["ok", "fail"]


class ReadyResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"status": "ready", "checks": {"database": "ok", "livekit": "ok"}}]
        }
    )

    status: Literal["ready", "not_ready"]
    checks: ReadyChecks


async def probe_livekit(url: str) -> None:
    """Raise when LiveKit does not answer HTTP. Any HTTP status counts as reachable."""
    http_url = url.replace("wss://", "https://", 1).replace("ws://", "http://", 1)
    async with httpx.AsyncClient(timeout=LIVEKIT_PROBE_TIMEOUT_S, follow_redirects=False) as client:
        await client.get(http_url)


def get_livekit_probe() -> LiveKitProbe:
    """Dependency so tests can replace the network probe."""
    return probe_livekit


@router.head("/healthz", include_in_schema=False, response_model=None)
@router.get(
    "/healthz",
    operation_id="getHealth",
    summary="Liveness probe",
    openapi_extra={"security": []},  # public: clients must not send the Bearer key
    response_model=HealthResponse,
)
async def healthz() -> HealthResponse:
    """The process is alive. Does not touch the database or LiveKit."""
    return HealthResponse(status="ok")


@router.head("/readyz", include_in_schema=False, response_model=None)
@router.get(
    "/readyz",
    operation_id="getReadiness",
    summary="Readiness probe",
    openapi_extra={"security": []},  # public: clients must not send the Bearer key
    response_model=ReadyResponse,
    responses={503: {"model": ReadyResponse, "description": "A dependency is unreachable."}},
)
async def readyz(
    settings: AppSettings,
    session: DbSession,
    probe: Annotated[LiveKitProbe, Depends(get_livekit_probe)],
) -> ReadyResponse | JSONResponse:
    """Checks the database (`SELECT 1`) and LiveKit (short HTTP GET). Only statuses are returned."""

    async def check_database() -> None:
        await session.execute(text("SELECT 1"))

    async def check_livekit() -> None:
        await probe(settings.livekit_url)

    results = await asyncio.gather(
        asyncio.wait_for(check_database(), CHECK_TIMEOUT_S),
        asyncio.wait_for(check_livekit(), CHECK_TIMEOUT_S),
        return_exceptions=True,
    )
    names = ("database", "livekit")
    # Log the exception class only: messages may embed URLs or credentials.
    for name, result in zip(names, results, strict=True):
        if isinstance(result, BaseException):
            log.warning("readiness_check_failed", check=name, error=type(result).__name__)
    checks = ReadyChecks(
        database="fail" if isinstance(results[0], BaseException) else "ok",
        livekit="fail" if isinstance(results[1], BaseException) else "ok",
    )
    if "fail" in (checks.database, checks.livekit):
        body = ReadyResponse(status="not_ready", checks=checks)
        return JSONResponse(body.model_dump(), status_code=503)
    return ReadyResponse(status="ready", checks=checks)
