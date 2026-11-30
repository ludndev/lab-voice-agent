"""Shared harness for the call route and webhook tests: the real app (no lifespan) wired to a
temporary SQLite database, a fake LiveKit client, recording channels and an injectable clock."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from livekit.api import AccessToken, VideoGrants
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from livekit_fakes import LK_KEY, LK_SECRET, FakeLiveKit, make_settings
from voicelab.api.main import create_app
from voicelab.channels.web import WebChannel
from voicelab.core.channels import ChannelRegistry
from voicelab.core.config import Settings
from voicelab.core.db import create_engine, create_session_factory
from voicelab.core.logs import configure_logging
from voicelab.core.models import Base, Call, CallEvent
from voicelab.core.seed import seed_defaults
from voicelab.core.services.calls import CallService
from voicelab.core.services.lifecycle import CallLifecycle
from voicelab.core.services.livekit import LiveKitRoomManager

ADMIN_KEY = "".join(["adm", "in"]) * 10
T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
Factory = async_sessionmaker[AsyncSession]


def auth(key: str = ADMIN_KEY) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw: float) -> None:
        self.now += timedelta(**kw)


class RecordingChannel(WebChannel):
    """`web` channel that records every call and can fail or return no platform call id."""

    def __init__(self, name: str = "web") -> None:
        self.name = name
        self.cards: list[dict[str, Any]] = []
        self.added: list[tuple[str, str]] = []
        self.removed: list[tuple[str, str]] = []
        self.ended: list[tuple[str, int]] = []
        self.register_none = False
        self.fail: set[str] = set()

    def _maybe_fail(self, op: str) -> None:
        if op in self.fail:
            raise RuntimeError(f"{op} secret-looking detail")

    async def register_call(
        self, *, call_id: str, join_url: str, title: str, user_id: str
    ) -> str | None:
        self._maybe_fail("register_call")
        return None if self.register_none else f"{self.name}-{call_id}"

    async def post_call_card(
        self,
        *,
        channel_call_id: str | None,
        user_id: str,
        conversation_id: str | None,
        fallback_url: str | None = None,
    ) -> None:
        self._maybe_fail("post_call_card")
        self.cards.append(
            {
                "channel_call_id": channel_call_id,
                "user_id": user_id,
                "conversation_id": conversation_id,
                "fallback_url": fallback_url,
            }
        )

    async def add_participant(self, *, channel_call_id: str, user_id: str) -> None:
        self._maybe_fail("add_participant")
        self.added.append((channel_call_id, user_id))

    async def remove_participant(self, *, channel_call_id: str, user_id: str) -> None:
        self._maybe_fail("remove_participant")
        self.removed.append((channel_call_id, user_id))

    async def end_call(self, *, channel_call_id: str, duration_s: int) -> None:
        self._maybe_fail("end_call")
        self.ended.append((channel_call_id, duration_s))


class Harness:
    def __init__(self, tmp_path: Path, engine: AsyncEngine, **settings_kw: Any) -> None:
        self.db_path = tmp_path / "api.db"
        self.engine = engine
        self.factory: Factory = create_session_factory(engine)
        self.settings: Settings = make_settings(
            database_url=f"sqlite+aiosqlite:///{self.db_path}",
            admin_api_key=ADMIN_KEY,
            app_env="test",
            public_base_url="https://lab.example.org",
            livekit_public_url="wss://lk.example.org",
            **settings_kw,
        )
        self.clock = Clock()
        self.fake = FakeLiveKit()
        self.channel = RecordingChannel("web")
        self.channels = ChannelRegistry("test")
        self.channels.register(self.channel)
        self.rooms = LiveKitRoomManager(self.fake, self.factory, self.settings)
        self.slept: list[float] = []
        self.gate = asyncio.Event()
        self.lifecycle = CallLifecycle(
            self.factory, self.channels, self.rooms, clock=self.clock, sleep=self._sleep
        )
        self.calls = CallService(
            self.factory,
            self.channels,
            self.settings,
            rooms=self.rooms,
            lifecycle=self.lifecycle,
            clock=self.clock,
        )
        self.log_stream = io.StringIO()
        self.app = create_app(self.settings)
        configure_logging("test", stream=self.log_stream)
        state = self.app.state
        state.session_factory = self.factory
        state.channels = self.channels
        state.rooms = self.rooms
        state.lifecycle = self.lifecycle
        state.calls = self.calls
        state.clock = self.clock

    async def _sleep(self, delay: float) -> None:
        self.slept.append(delay)
        await self.gate.wait()

    async def settle(self) -> None:
        """Let timers and background side effects finish (the sleep gate is opened)."""
        self.gate.set()
        for _ in range(5):
            await asyncio.sleep(0)
        while self.lifecycle.pending_timers() or self.lifecycle._inflight:  # noqa: ASYNC110
            await asyncio.sleep(0.005)
        await self.lifecycle.drain()

    # ------------------------------------------------------------------ database helpers

    async def call(self, call_id: str) -> Call:
        async with self.factory() as s:
            return (await s.execute(select(Call).where(Call.id == call_id))).scalar_one()

    async def events(self, call_id: str) -> list[CallEvent]:
        async with self.factory() as s:
            rows = await s.scalars(
                select(CallEvent).where(CallEvent.call_id == call_id).order_by(CallEvent.at)
            )
            return list(rows)

    async def event_types(self, call_id: str) -> list[str]:
        return [e.type for e in await self.events(call_id)]

    def logs(self) -> str:
        return self.log_stream.getvalue()

    def db_bytes(self) -> bytes:
        data = b""
        for suffix in ("", "-wal", "-shm"):
            path = Path(str(self.db_path) + suffix)
            if path.exists():
                data += path.read_bytes()
        return data


@pytest.fixture
async def api(tmp_path: Path) -> AsyncIterator[Harness]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'api.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    harness = Harness(tmp_path, engine)
    async with harness.factory() as s:
        await seed_defaults(s)
    yield harness
    harness.gate.set()
    await harness.lifecycle.shutdown()
    await engine.dispose()


@pytest.fixture
async def api_client(api: Harness) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=api.app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def assert_problem(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["code"] == code
    assert body["status"] == status
    assert body["type"] == f"urn:voicelab:problem:{code}"
    return body


# ------------------------------------------------------------------ LiveKit webhook signing


def body_hash(raw: bytes) -> str:
    return base64.b64encode(hashlib.sha256(raw).digest()).decode()


def sign_webhook(
    raw: bytes,
    *,
    key: str = LK_KEY,
    secret: str = LK_SECRET,
    ttl: timedelta | None = None,
    sha256: str | None = None,
) -> str:
    """A webhook JWT built by the installed livekit-api, like the server does."""
    token = AccessToken(key, secret).with_grants(VideoGrants())
    if ttl is not None:
        token = token.with_ttl(ttl)
    return token.with_sha256(sha256 or body_hash(raw)).to_jwt()


def webhook_body(
    event: str,
    room: str,
    identity: str | None = None,
    kind: str = "STANDARD",
    sid: str | None = None,
    disconnect_reason: str | None = None,
    joined_at_ms: int | None = None,
    **extra: Any,
) -> bytes:
    payload: dict[str, Any] = {
        "event": event,
        "id": f"EV_{event}",
        "createdAt": "1767268800",
        "room": {"name": room},
        **extra,
    }
    if identity is not None:
        payload["participant"] = {"identity": identity, "kind": kind}
        if sid is not None:
            payload["participant"]["sid"] = sid
        if joined_at_ms is not None:
            payload["participant"]["joinedAtMs"] = str(joined_at_ms)
        if disconnect_reason is not None:
            payload["participant"]["disconnectReason"] = disconnect_reason
    return json.dumps(payload).encode()


async def post_webhook(
    client: httpx.AsyncClient, raw: bytes, *, token: str | None = None, **sign_kw: Any
) -> httpx.Response:
    headers = {"Content-Type": "application/webhook+json"}
    headers["Authorization"] = token if token is not None else sign_webhook(raw, **sign_kw)
    return await client.post("/webhooks/livekit", content=raw, headers=headers)
