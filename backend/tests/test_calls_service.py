import asyncio
import logging
import os
import sqlite3
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from voicelab.channels.base import CallsPort, ChannelStatus
from voicelab.channels.web import WebChannel, register_web_channel
from voicelab.core.channels import ChannelRegistry
from voicelab.core.config import Settings
from voicelab.core.db import create_engine, create_session_factory
from voicelab.core.errors import (
    CallNotFound,
    ChannelFailed,
    DomainError,
    InvalidTransition,
    JoinKeyExpired,
    JoinKeyInvalid,
    JoinKeyUsed,
    RoomFailed,
    UnknownChannel,
    UserNotAllowed,
)
from voicelab.core.models import TERMINAL_STATUSES, Base, Call, CallEvent, CallStatus, JoinKey
from voicelab.core.services.calls import (
    ALLOWED_TRANSITIONS,
    JOIN_KEY_TTL,
    CallService,
    consume_join_key,
    hash_join_key,
    issue_join_key,
    sanitize_reason,
    transition,
)

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[tuple[AsyncEngine, Factory, Path]]:
    path = tmp_path / "calls.db"
    engine = create_engine(f"sqlite+aiosqlite:///{path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine, create_session_factory(engine), path
    await engine.dispose()


@pytest.fixture
def factory(db: tuple[AsyncEngine, Factory, Path]) -> Factory:
    return db[1]


PROD_OVERRIDES: dict[str, Any] = {
    "admin_api_key": "a" * 40,
    "livekit_api_key": "prodkey",
    "livekit_api_secret": "b" * 40,
    "public_base_url": "https://voice.example.org",
    "livekit_public_url": "wss://lk.example.org",
}


def make_settings(**kw: Any) -> Settings:
    if kw.get("app_env") == "prod":
        kw = {**PROD_OVERRIDES, **kw}
    return Settings(_env_file=None, **kw)  # type: ignore[call-arg]


async def make_call(factory: Factory, status: CallStatus = CallStatus.RINGING) -> str:
    async with factory() as s, s.begin():
        call = Call(
            channel="web",
            channel_user_id="U1",
            room_name="call-x",
            status=status.value,
            created_at=T0,
            started_at=T0 if status is CallStatus.ACTIVE else None,
        )
        s.add(call)
        await s.flush()
        return call.id


async def do_transition(
    factory: Factory, call_id: str, to: CallStatus, now: datetime = T0, **kw: Any
) -> bool:
    async with factory() as s, s.begin():
        return await transition(s, call_id, to, event_type=f"t.{to.value}", now=now, **kw)


async def get_call(factory: Factory, call_id: str) -> Call:
    async with factory() as s:
        return (await s.execute(select(Call).where(Call.id == call_id))).scalar_one()


# ------------------------------------------------------------------ state machine


def test_transition_table_matches_architecture() -> None:
    assert ALLOWED_TRANSITIONS[CallStatus.RINGING] == {
        CallStatus.ACTIVE,
        CallStatus.MISSED,
        CallStatus.REJECTED,
        CallStatus.FAILED,
    }
    assert ALLOWED_TRANSITIONS[CallStatus.ACTIVE] == {CallStatus.COMPLETED, CallStatus.FAILED}
    for status in TERMINAL_STATUSES:
        assert ALLOWED_TRANSITIONS[status] == frozenset()
    assert set(ALLOWED_TRANSITIONS) == set(CallStatus)


@pytest.mark.parametrize("src", list(CallStatus))
@pytest.mark.parametrize("dst", list(CallStatus))
async def test_every_transition_pair(factory: Factory, src: CallStatus, dst: CallStatus) -> None:
    call_id = await make_call(factory, src)
    if dst in ALLOWED_TRANSITIONS[src]:
        assert await do_transition(factory, call_id, dst, T0 + timedelta(seconds=42)) is True
        call = await get_call(factory, call_id)
        assert call.status == dst.value
        async with factory() as s:
            events = (await s.execute(select(CallEvent).where(CallEvent.call_id == call_id))).all()
        assert len(events) == 1
    else:
        with pytest.raises(InvalidTransition) as exc:
            await do_transition(factory, call_id, dst)
        assert exc.value.code == "invalid_transition"
        assert (await get_call(factory, call_id)).status == src.value
        async with factory() as s:
            assert (await s.execute(select(CallEvent))).first() is None


async def test_unknown_call(factory: Factory) -> None:
    with pytest.raises(CallNotFound):
        await do_transition(factory, "nope", CallStatus.ACTIVE)


async def test_timestamps_and_duration(factory: Factory) -> None:
    call_id = await make_call(factory)
    await do_transition(factory, call_id, CallStatus.ACTIVE, T0 + timedelta(seconds=3))
    call = await get_call(factory, call_id)
    assert call.started_at == T0 + timedelta(seconds=3)
    assert call.ended_at is None and call.duration_s is None
    await do_transition(factory, call_id, CallStatus.COMPLETED, T0 + timedelta(seconds=75.9))
    call = await get_call(factory, call_id)
    assert call.ended_at == T0 + timedelta(seconds=75.9)
    assert call.duration_s == 72
    assert call.started_at == T0 + timedelta(seconds=3)


@pytest.mark.parametrize("dst", [CallStatus.MISSED, CallStatus.REJECTED, CallStatus.FAILED])
async def test_never_started_call_has_zero_duration(factory: Factory, dst: CallStatus) -> None:
    call_id = await make_call(factory)
    await do_transition(factory, call_id, dst, T0 + timedelta(seconds=60))
    call = await get_call(factory, call_id)
    assert call.started_at is None
    assert call.ended_at == T0 + timedelta(seconds=60)
    assert call.duration_s == 0


async def test_idempotent_flag(factory: Factory) -> None:
    call_id = await make_call(factory)
    assert await do_transition(factory, call_id, CallStatus.MISSED) is True
    assert await do_transition(factory, call_id, CallStatus.MISSED, idempotent=True) is False
    with pytest.raises(InvalidTransition):
        await do_transition(factory, call_id, CallStatus.MISSED)
    with pytest.raises(InvalidTransition):  # idempotent only covers "already in that state"
        await do_transition(factory, call_id, CallStatus.REJECTED, idempotent=True)
    async with factory() as s:
        assert len((await s.execute(select(CallEvent))).all()) == 1


async def test_concurrent_conflicting_transitions_one_winner(factory: Factory) -> None:
    call_id = await make_call(factory)
    # mutually exclusive from ringing (failed/completed could legally follow active)
    targets = [CallStatus.ACTIVE, CallStatus.MISSED, CallStatus.REJECTED]

    async def attempt(i: int) -> CallStatus | None:
        to = targets[i % len(targets)]
        try:
            await do_transition(factory, call_id, to)
        except InvalidTransition:
            return None
        return to

    results = await asyncio.gather(*(attempt(i) for i in range(50)))
    winners = [r for r in results if r is not None]
    assert len(winners) == 1
    assert (await get_call(factory, call_id)).status == winners[0].value
    async with factory() as s:
        assert len((await s.execute(select(CallEvent))).all()) == 1


# ------------------------------------------------------------------ join keys


async def issue(factory: Factory, call_id: str, now: datetime = T0) -> str:
    async with factory() as s, s.begin():
        return await issue_join_key(s, call_id, now=now)


async def consume(factory: Factory, call_id: str, key: str, now: datetime = T0) -> None:
    async with factory() as s, s.begin():
        await consume_join_key(s, call_id, key, now=now)


async def test_issue_stores_only_hash(db: tuple[AsyncEngine, Factory, Path]) -> None:
    _, factory, path = db
    call_id = await make_call(factory)
    key = await issue(factory, call_id)
    assert len(key) >= 43  # 32 bytes, urlsafe base64
    assert (await issue(factory, call_id)) != key
    async with factory() as s:
        rows = (await s.execute(select(JoinKey))).scalars().all()
    assert {r.key_hash for r in rows} >= {hash_join_key(key)}
    assert all(len(r.key_hash) == 64 and r.key_hash != key for r in rows)
    assert rows[0].expires_at == T0 + JOIN_KEY_TTL == T0 + timedelta(minutes=5)
    await db[0].dispose()  # flush WAL into the main file
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    raw = b"".join(p.read_bytes() for p in path.parent.glob("calls.db*"))
    assert key.encode() not in raw


async def test_consume_single_use(factory: Factory) -> None:
    call_id = await make_call(factory)
    key = await issue(factory, call_id)
    await consume(factory, call_id, key)
    with pytest.raises(JoinKeyUsed) as exc:
        await consume(factory, call_id, key)
    assert exc.value.code == "join_key_used"


async def test_consume_50_parallel_exactly_one_wins(factory: Factory) -> None:
    call_id = await make_call(factory)
    key = await issue(factory, call_id)

    async def attempt() -> str:
        try:
            await consume(factory, call_id, key)
        except JoinKeyUsed:
            return "used"
        return "ok"

    results = await asyncio.gather(*(attempt() for _ in range(50)))
    assert results.count("ok") == 1
    assert results.count("used") == 49


async def test_expiry_boundary_with_injected_clock(factory: Factory) -> None:
    call_id = await make_call(factory)
    expiry = T0 + JOIN_KEY_TTL
    just_before = await issue(factory, call_id)
    at = await issue(factory, call_id)
    after = await issue(factory, call_id)
    await consume(factory, call_id, just_before, expiry - timedelta(microseconds=1))
    with pytest.raises(JoinKeyExpired) as exc:
        await consume(factory, call_id, at, expiry)
    assert exc.value.code == "join_key_expired"
    with pytest.raises(JoinKeyExpired):
        await consume(factory, call_id, after, expiry + timedelta(seconds=1))


async def test_invalid_keys(factory: Factory) -> None:
    call_id = await make_call(factory)
    other_id = await make_call(factory)
    key = await issue(factory, call_id)
    for bad in ["", "x" * 600, "nope", key + "A", "\ud800"]:
        with pytest.raises(JoinKeyInvalid) as exc:
            await consume(factory, call_id, bad)
        assert exc.value.code == "join_key_invalid"
    with pytest.raises(JoinKeyInvalid):  # valid key, wrong call
        await consume(factory, other_id, key)
    await consume(factory, call_id, key)  # still usable on the right call


@pytest.mark.parametrize("dst", [CallStatus.MISSED, CallStatus.REJECTED, CallStatus.FAILED])
async def test_keys_die_when_call_terminal(factory: Factory, dst: CallStatus) -> None:
    call_id = await make_call(factory)
    key = await issue(factory, call_id)
    await do_transition(factory, call_id, dst, T0 + timedelta(seconds=10))
    with pytest.raises(JoinKeyExpired):
        await consume(factory, call_id, key, T0 + timedelta(seconds=10))
    with pytest.raises(JoinKeyExpired):  # even with a clock set before the transition
        await consume(factory, call_id, key, T0)


async def test_key_usable_while_active(factory: Factory) -> None:
    call_id = await make_call(factory)
    key = await issue(factory, call_id)
    await do_transition(factory, call_id, CallStatus.ACTIVE)
    await consume(factory, call_id, key)


# ------------------------------------------------------------------ channels


class RecordingChannel:
    name = "slack"

    def __init__(self, result: str | None = "slack-call-1", exc: Exception | None = None) -> None:
        self.result = result
        self.exc = exc
        self.registered: list[dict[str, str]] = []

    async def start(self, calls: CallsPort) -> None: ...

    async def stop(self) -> None: ...

    async def status(self) -> ChannelStatus:
        return ChannelStatus(name=self.name, connected=True)

    async def register_call(
        self, *, call_id: str, join_url: str, title: str, user_id: str
    ) -> str | None:
        if self.exc:
            raise self.exc
        self.registered.append({"call_id": call_id, "join_url": join_url, "user_id": user_id})
        return self.result

    async def post_call_card(self, **kw: Any) -> None: ...

    async def add_participant(self, **kw: Any) -> None: ...

    async def remove_participant(self, **kw: Any) -> None: ...

    async def end_call(self, **kw: Any) -> None: ...

    async def notify(self, **kw: Any) -> None: ...

    async def search_users(self, query: str, limit: int = 10) -> list[Any]:
        return []


def test_registry() -> None:
    reg = ChannelRegistry("dev")
    chan = RecordingChannel()
    reg.register(chan)
    assert reg.get("slack") is chan
    assert "slack" in reg and reg.names() == ["slack"]
    with pytest.raises(UnknownChannel) as exc:
        reg.get("teams")
    assert exc.value.code == "unknown_channel"
    with pytest.raises(ValueError, match="already registered"):
        reg.register(RecordingChannel())


def test_web_channel_gating() -> None:
    for env in ("dev", "test"):
        reg = ChannelRegistry(env)
        assert register_web_channel(reg) is True
        assert isinstance(reg.get("web"), WebChannel)
    prod = ChannelRegistry("prod")
    assert register_web_channel(prod) is False
    assert "web" not in prod
    with pytest.raises(UnknownChannel):
        prod.register(WebChannel())
    with pytest.raises(UnknownChannel):
        prod.get("web")
    prod.register(RecordingChannel())  # other channels are fine in prod


async def test_web_channel_is_noop() -> None:
    web = WebChannel()
    assert await web.register_call(call_id="C1", join_url="u", title="t", user_id="U") == "web-C1"
    assert await web.post_call_card(channel_call_id=None, user_id="U", conversation_id=None) is None
    assert (await web.status()).connected
    users = await web.search_users("anything", 5)
    assert len(users) == 1 and users[0].id == "web-dev-user"
    assert await web.search_users("x", 0) == []


# ------------------------------------------------------------------ allowlist


def test_is_user_allowed(factory: Factory) -> None:
    def svc(env: str, ids: list[str]) -> CallService:
        return CallService(
            factory,
            ChannelRegistry(env),
            make_settings(app_env=env, slack_allowed_user_ids=ids),
        )

    s = svc("dev", ["U1", "U2"])
    assert s.is_user_allowed(channel="slack", user_id="U1")
    assert not s.is_user_allowed(channel="slack", user_id="U3")
    assert not svc("dev", []).is_user_allowed(channel="slack", user_id="U1")  # empty = nobody
    assert s.is_user_allowed(channel="web", user_id="anyone")
    assert svc("test", []).is_user_allowed(channel="web", user_id="anyone")
    assert not svc("prod", ["U1"]).is_user_allowed(channel="web", user_id="anyone")
    assert not s.is_user_allowed(channel="teams", user_id="U1")


def test_sanitize_reason() -> None:
    assert sanitize_reason(None) is None
    assert sanitize_reason("  \n\t ") is None
    assert sanitize_reason("a\x00b\x1b[31mc\r\nd‮e") == "a b [31mc d e"
    assert sanitize_reason("x" * 500) == "x" * 200
    assert sanitize_reason("Bonjour  le   monde") == "Bonjour le monde"


# ------------------------------------------------------------------ CallService


class FakeRooms:
    def __init__(self, fail_create: bool = False) -> None:
        self.fail_create = fail_create
        self.created: list[str] = []
        self.deleted: list[str] = []
        self.dispatched: list[tuple[str, str]] = []

    async def create_room(self, room_name: str) -> None:
        if self.fail_create:
            raise RuntimeError("boom https://livekit.invalid/secret")
        self.created.append(room_name)

    async def delete_room(self, room_name: str) -> None:
        self.deleted.append(room_name)

    async def dispatch_agent(self, room_name: str, call_id: str) -> None:
        self.dispatched.append((room_name, call_id))


def build_service(
    factory: Factory,
    channel: RecordingChannel | None,
    rooms: FakeRooms | None = None,
    clock: Callable[[], datetime] = lambda: T0,
    allowed: list[str] | None = None,
) -> CallService:
    reg = ChannelRegistry("dev")
    if channel is not None:
        reg.register(channel)
    register_web_channel(reg)
    settings = make_settings(
        app_env="dev",
        public_base_url="https://voice.example.org/",
        slack_allowed_user_ids=["U1"] if allowed is None else allowed,
    )
    return CallService(factory, reg, settings, rooms=rooms, clock=clock)


async def all_events(factory: Factory) -> list[CallEvent]:
    async with factory() as s:
        return list((await s.execute(select(CallEvent).order_by(CallEvent.at))).scalars())


async def test_start_call_happy_path(
    db: tuple[AsyncEngine, Factory, Path], caplog: pytest.LogCaptureFixture
) -> None:
    _, factory, path = db
    caplog.set_level(logging.DEBUG)
    chan = RecordingChannel()
    rooms = FakeRooms()
    svc = build_service(factory, chan, rooms)
    started = await svc.start_call(
        channel="slack", user_id="U1", conversation_id="D1", reason="  hello\nworld\x00 "
    )
    call = await get_call(factory, started.call_id)
    assert call.status == "ringing" and len(call.id) == 26
    assert call.room_name == f"call-{call.id}"
    assert call.reason == "hello world"
    assert call.channel_call_id == "slack-call-1" == started.channel_call_id
    assert call.channel_conversation_id == "D1" and call.channel_user_id == "U1"
    assert started.reason == "hello world" and started.title
    assert rooms.created == [call.room_name]
    assert rooms.dispatched == [(call.room_name, call.id)]

    prefix = f"https://voice.example.org/join/?id={call.id}&k="
    assert started.join_url.startswith(prefix)
    key = started.join_url.removeprefix(prefix)
    assert chan.registered[0]["join_url"] == started.join_url
    assert len(key) >= 43

    # the key is consumable once, through the API-level function
    await consume(factory, call.id, key)
    with pytest.raises(JoinKeyUsed):
        await consume(factory, call.id, key)

    events = await all_events(factory)
    assert {e.type for e in events} == {"call.created", "channel.registered"}
    blob = repr([(e.type, e.payload) for e in events])
    assert key not in blob and "join" not in blob and "https://" not in blob

    # nothing leaks to logs, DB file or events
    assert key not in caplog.text and started.join_url not in caplog.text
    assert caplog.records  # the logger did speak
    await db[0].dispose()
    raw = b"".join(p.read_bytes() for p in path.parent.glob("calls.db*"))
    assert key.encode() not in raw and b"/join/" not in raw


async def test_start_call_without_channel_call_id(factory: Factory) -> None:
    svc = build_service(factory, RecordingChannel(result=None))
    started = await svc.start_call(channel="slack", user_id="U1", conversation_id=None, reason=None)
    assert started.channel_call_id is None and started.reason is None
    call = await get_call(factory, started.call_id)
    assert call.channel_call_id is None and call.status == "ringing"
    types = {e.type for e in await all_events(factory)}
    assert "channel.fallback_mode" in types


async def test_start_call_channel_failure_marks_failed(
    factory: Factory, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    rooms = FakeRooms()
    chan = RecordingChannel(exc=RuntimeError("slack said no token=abc"))
    svc = build_service(factory, chan, rooms)
    with pytest.raises(ChannelFailed) as exc:
        await svc.start_call(channel="slack", user_id="U1", conversation_id=None, reason=None)
    assert exc.value.code == "channel_failed"
    async with factory() as s:
        call = (await s.execute(select(Call))).scalar_one()
    assert call.status == "failed" and call.duration_s == 0
    events = await all_events(factory)
    failed = [e for e in events if e.type == "call.failed"]
    assert len(failed) == 1
    assert failed[0].payload["stage"] == "register_call"
    assert failed[0].payload["error"] == "RuntimeError"
    assert "token" not in repr(failed[0].payload)
    assert rooms.deleted == [call.room_name]
    assert "token=abc" not in caplog.text


async def test_start_call_room_failure_marks_failed(factory: Factory) -> None:
    chan = RecordingChannel()
    svc = build_service(factory, chan, FakeRooms(fail_create=True))
    with pytest.raises(RoomFailed):
        await svc.start_call(channel="slack", user_id="U1", conversation_id=None, reason=None)
    async with factory() as s:
        call = (await s.execute(select(Call))).scalar_one()
    assert call.status == "failed"
    assert chan.registered == []
    assert "livekit.invalid" not in repr([e.payload for e in await all_events(factory)])


async def test_start_call_refusals(factory: Factory) -> None:
    svc = build_service(factory, RecordingChannel())
    with pytest.raises(UnknownChannel):
        await svc.start_call(channel="teams", user_id="U1", conversation_id=None, reason=None)
    with pytest.raises(UserNotAllowed) as exc:
        await svc.start_call(channel="slack", user_id="U9", conversation_id=None, reason=None)
    assert exc.value.code == "user_not_allowed"
    with pytest.raises(UserNotAllowed):
        await svc.start_call(channel="slack", user_id="U" * 65, conversation_id=None, reason=None)
    empty = build_service(factory, RecordingChannel(), allowed=[])
    with pytest.raises(UserNotAllowed):
        await empty.start_call(channel="slack", user_id="U1", conversation_id=None, reason=None)
    async with factory() as s:
        assert (await s.execute(select(Call))).first() is None


async def test_start_call_web_channel(factory: Factory) -> None:
    svc = build_service(factory, None)
    started = await svc.start_call(
        channel="web", user_id="web-dev-user", conversation_id=None, reason="dev"
    )
    assert started.channel_call_id == f"web-{started.call_id}"


async def test_mark_rejected(factory: Factory) -> None:
    rooms = FakeRooms()
    svc = build_service(factory, RecordingChannel(), rooms)
    started = await svc.start_call(channel="slack", user_id="U1", conversation_id=None, reason=None)
    cid = started.channel_call_id
    assert cid is not None

    await svc.mark_rejected(channel_call_id="unknown", user_id="U1")  # unknown: no-op
    await svc.mark_rejected(channel_call_id=cid, user_id="U2")  # not the recipient: ignored
    assert (await get_call(factory, started.call_id)).status == "ringing"

    await svc.mark_rejected(channel_call_id=cid, user_id="U1")
    call = await get_call(factory, started.call_id)
    assert call.status == "rejected" and call.ended_at is not None and call.duration_s == 0
    assert rooms.deleted == [call.room_name]
    await svc.mark_rejected(channel_call_id=cid, user_id="U1")  # replay: no-op
    assert rooms.deleted == [call.room_name]
    assert [e.type for e in await all_events(factory)].count("call.rejected") == 1


async def test_mark_rejected_on_active_call_is_noop(factory: Factory) -> None:
    svc = build_service(factory, RecordingChannel())
    started = await svc.start_call(channel="slack", user_id="U1", conversation_id=None, reason=None)
    await do_transition(factory, started.call_id, CallStatus.ACTIVE)
    await svc.mark_rejected(channel_call_id="slack-call-1", user_id=None)
    assert (await get_call(factory, started.call_id)).status == "active"


def test_domain_errors_carry_codes() -> None:
    for exc, code in [
        (InvalidTransition("ringing", "completed"), "invalid_transition"),
        (JoinKeyInvalid(), "join_key_invalid"),
        (JoinKeyExpired(), "join_key_expired"),
        (JoinKeyUsed(), "join_key_used"),
        (UnknownChannel(), "unknown_channel"),
        (UserNotAllowed(), "user_not_allowed"),
        (ChannelFailed(), "channel_failed"),
    ]:
        assert isinstance(exc, DomainError) and exc.code == code


# ------------------------------------------------------------------ Postgres sanity (opt-in)

POSTGRES_URL = os.environ.get("TEST_POSTGRES_URL")


@pytest.mark.skipif(not POSTGRES_URL, reason="set TEST_POSTGRES_URL (postgresql+asyncpg://...)")
async def test_postgres_cas_semantics() -> None:
    assert POSTGRES_URL
    engine = create_engine(POSTGRES_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    pg_factory = create_session_factory(engine)
    try:
        call_id = await make_call(pg_factory)
        key = await issue(pg_factory, call_id)

        async def use() -> str:
            try:
                await consume(pg_factory, call_id, key)
            except JoinKeyUsed:
                return "used"
            return "ok"

        results = await asyncio.gather(*(use() for _ in range(50)))
        assert results.count("ok") == 1 and results.count("used") == 49

        targets = [CallStatus.ACTIVE, CallStatus.MISSED, CallStatus.REJECTED]

        async def go(i: int) -> bool:
            try:
                await do_transition(pg_factory, call_id, targets[i % 3])
            except InvalidTransition:
                return False
            return True

        assert (await asyncio.gather(*(go(i) for i in range(50)))).count(True) == 1
        call = await get_call(pg_factory, call_id)
        assert call.status in {"active", "missed", "rejected"}
        if call.status == "active":
            await do_transition(
                pg_factory, call_id, CallStatus.COMPLETED, T0 + timedelta(seconds=5)
            )
            assert (await get_call(pg_factory, call_id)).duration_s is not None
        with pytest.raises(JoinKeyUsed):
            await consume(pg_factory, call_id, key)
    finally:
        await engine.dispose()
