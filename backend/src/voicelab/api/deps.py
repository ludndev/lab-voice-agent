"""Shared FastAPI dependencies. Everything comes from `app.state`, filled by the lifespan."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import datetime
from typing import Annotated, Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voicelab.api.errors import ApiError, ErrorCode
from voicelab.core.channels import ChannelRegistry
from voicelab.core.config import Settings
from voicelab.core.services.calls import CallService
from voicelab.core.services.lifecycle import CallLifecycle


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        yield session


AppSettings = Annotated[Settings, Depends(get_app_settings)]
DbSession = Annotated[AsyncSession, Depends(get_db_session)]


def get_session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    return request.app.state.session_factory


def _service(request: Request, name: str) -> Any:
    value = getattr(request.app.state, name, None)
    if value is None:
        raise ApiError(503, ErrorCode.SERVICE_UNAVAILABLE, "The service is not ready.")
    return value


def get_call_service(request: Request) -> CallService:
    return _service(request, "calls")


def get_lifecycle(request: Request) -> CallLifecycle:
    return _service(request, "lifecycle")


def get_channels(request: Request) -> ChannelRegistry:
    return _service(request, "channels")


def get_clock(request: Request) -> Callable[[], datetime]:
    return request.app.state.clock


SessionFactory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
Calls = Annotated[CallService, Depends(get_call_service)]
Lifecycle = Annotated[CallLifecycle, Depends(get_lifecycle)]
Channels = Annotated[ChannelRegistry, Depends(get_channels)]
Clock = Annotated[Callable[[], datetime], Depends(get_clock)]
