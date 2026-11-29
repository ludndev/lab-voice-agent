"""T-039: LiveKit room manager, dispatch metadata, join token and the real client (offline)."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from livekit import api as lk_api
from livekit.protocol.agent_dispatch import AgentDispatch, CreateAgentDispatchRequest
from livekit.protocol.models import Room
from livekit.protocol.room import (
    CreateRoomRequest,
    DeleteRoomRequest,
    ListRoomsRequest,
    ListRoomsResponse,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from livekit_fakes import (
    LK_KEY,
    LK_SECRET,
    LLM_KEY,
    STT_KEY,
    TTS_KEY,
    FakeLiveKit,
    make_settings,
)
from voicelab.channels.web import WebChannel
from voicelab.core.channels import ChannelRegistry
from voicelab.core.db import create_engine, create_session_factory
from voicelab.core.errors import DispatchFailed, DomainError, RoomFailed
from voicelab.core.models import AgentProfile, Base, Call, ProviderConfig
from voicelab.core.seed import seed_defaults
from voicelab.core.services.calls import CallService, RoomManager
from voicelab.core.services.livekit import (
    AGENT_NAME,
    JOIN_TOKEN_TTL,
    MAX_DISPATCH_METADATA_BYTES,
    LiveKitError,
    LiveKitNotFound,
    LiveKitRoomManager,
    RealLiveKitClient,
    _map_error,
    mint_join_token,
    user_identity,
)

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[tuple[AsyncEngine, Factory]]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'lk.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = create_session_factory(engine)
    async with factory() as s:
        await seed_defaults(s)
    yield engine, factory
    await engine.dispose()


@pytest.fixture
def factory(db: tuple[AsyncEngine, Factory]) -> Factory:
    return db[1]


async def make_call(factory: Factory, reason: str | None = "  Rappeler\nle client ") -> Call:
    async with factory() as s, s.begin():
        call = Call(
            channel="web",
            channel_user_id="U1",
            room_name="call-x",
            reason=reason,
            created_at=T0,
        )
        s.add(call)
        await s.flush()
        call.room_name = f"call-{call.id}"
        return call


def manager(factory: Factory, fake: FakeLiveKit, **kw: Any) -> LiveKitRoomManager:
    return LiveKitRoomManager(fake, factory, make_settings(**kw))


# ------------------------------------------------------------------ rooms


async def test_create_room_options_and_idempotent_delete(factory: Factory) -> None:
    fake = FakeLiveKit()
    rooms = manager(factory, fake)
    await rooms.create_room("call-1")
    assert fake.rooms["call-1"] == {
        "empty_timeout": 120,
        "departure_timeout": 10,
        "max_participants": 1,  # agent-kind participants are not counted by LiveKit
    }
    await rooms.delete_room("call-1")
    await rooms.delete_room("call-1")  # already gone: 404 is fine
    await rooms.delete_room("never-existed")
    assert fake.rooms == {}


async def test_room_errors_map_to_domain_errors_without_detail(factory: Factory) -> None:
    fake = FakeLiveKit()
    rooms = manager(factory, fake)
    fake.fail["create_room"] = LiveKitError("create_room", code="unavailable", status=503)
    with pytest.raises(RoomFailed) as exc:
        await rooms.create_room("call-1")
    assert exc.value.code == "room_failed"
    fake.fail["delete_room"] = LiveKitError("delete_room", code="internal", status=500)
    with pytest.raises(RoomFailed):
        await rooms.delete_room("call-1")


async def test_existing_rooms_and_livekit_down(factory: Factory) -> None:
    fake = FakeLiveKit()
    rooms = manager(factory, fake)
    await rooms.create_room("call-a")
    assert await rooms.existing_rooms(["call-a", "call-b"]) == {"call-a"}
    assert await rooms.existing_rooms([]) == set()
    fake.fail["list_rooms"] = LiveKitError("list_rooms", code="ClientConnectorError")
    assert await rooms.existing_rooms(["call-a"]) is None


async def test_aclose_closes_the_client(factory: Factory) -> None:
    fake = FakeLiveKit()
    await manager(factory, fake).aclose()
    assert fake.closed


# ------------------------------------------------------------------ dispatch metadata


async def test_dispatch_metadata_golden(factory: Factory) -> None:
    call = await make_call(factory)
    fake = FakeLiveKit()
    await manager(factory, fake).dispatch_agent(call.room_name, call.id)
    assert len(fake.dispatches) == 1
    sent = fake.dispatches[0]
    assert sent["agent_name"] == AGENT_NAME == "voice-agent"
    assert sent["room"] == call.room_name
    metadata = json.loads(sent["metadata"])
    async with factory() as s:
        profile = await s.get(AgentProfile, "default")
    assert profile is not None
    assert metadata == {
        "version": 1,
        "call_id": call.id,
        "reason": "Rappeler le client",
        "language": "fr",
        "agent": {
            "system_prompt": profile.system_prompt,
            "greeting": profile.greeting,
            "max_duration_s": 600,
            "tools": ["end_call", "get_current_time"],
        },
        "providers": {
            "version": 1,
            "language": "fr",
            "llm": {
                "preset": "cloud-start",
                "base_url": "https://llm.example.org/v1",
                "model": "llm-model",
                "voice": None,
                "has_key": True,
            },
            "stt": {
                "preset": "cloud-start",
                "base_url": "https://stt.example.org/v1",
                "model": "stt-model",
                "voice": None,
                "has_key": True,
            },
            "tts": {
                "preset": "cloud-start",
                "base_url": "https://tts.example.org/v1",
                "model": "tts-model",
                "voice": "voice-1",
                "has_key": True,
            },
        },
    }


async def test_metadata_has_no_key_secret_or_join_data(factory: Factory) -> None:
    call = await make_call(factory)
    fake = FakeLiveKit()
    await manager(factory, fake).dispatch_agent(call.room_name, call.id)
    text = fake.dispatches[0]["metadata"]
    for secret in (LLM_KEY, STT_KEY, TTS_KEY, LK_SECRET, LK_KEY):
        assert secret not in text
    lowered = text.lower()
    for word in ("join_url", "join_key", "api_key", "secret", "token", "/join"):
        assert word not in lowered


async def test_metadata_is_reread_at_every_dispatch(factory: Factory) -> None:
    call = await make_call(factory)
    fake = FakeLiveKit()
    rooms = manager(factory, fake)
    await rooms.dispatch_agent(call.room_name, call.id)
    async with factory() as s, s.begin():
        profile = await s.get(AgentProfile, "default")
        assert profile is not None
        profile.greeting = "Salut, nouveau message."
        row = await s.get(ProviderConfig, "llm")
        assert row is not None
        row.model = "other-model"
    await rooms.dispatch_agent(call.room_name, call.id)
    first, second = (json.loads(d["metadata"]) for d in fake.dispatches)
    assert first["agent"]["greeting"] != second["agent"]["greeting"]
    assert second["agent"]["greeting"] == "Salut, nouveau message."
    assert second["providers"]["llm"]["model"] == "other-model"


async def test_dispatch_refused_when_providers_have_problems(factory: Factory) -> None:
    call = await make_call(factory)
    fake = FakeLiveKit()
    rooms = manager(factory, fake, stt_base_url="", stt_model="")
    with pytest.raises(DispatchFailed) as exc:
        await rooms.dispatch_agent(call.room_name, call.id)
    assert exc.value.code == "dispatch_failed"
    assert fake.dispatches == []
    text = str(exc.value)
    assert "stt: base_url is not set" in text
    for secret in (LLM_KEY, STT_KEY, TTS_KEY, LK_SECRET):
        assert secret not in text


async def test_dispatch_refused_when_metadata_too_large(factory: Factory) -> None:
    call = await make_call(factory)
    async with factory() as s, s.begin():
        profile = await s.get(AgentProfile, "default")
        assert profile is not None
        profile.system_prompt = "x" * (MAX_DISPATCH_METADATA_BYTES + 1)
    fake = FakeLiveKit()
    with pytest.raises(DispatchFailed, match="size limit"):
        await manager(factory, fake).dispatch_agent(call.room_name, call.id)
    assert fake.dispatches == []


async def test_dispatch_just_under_the_limit_is_sent_whole(factory: Factory) -> None:
    call = await make_call(factory)
    async with factory() as s, s.begin():
        profile = await s.get(AgentProfile, "default")
        assert profile is not None
        profile.system_prompt = "é" * 1000
    fake = FakeLiveKit()
    await manager(factory, fake).dispatch_agent(call.room_name, call.id)
    assert json.loads(fake.dispatches[0]["metadata"])["agent"]["system_prompt"] == "é" * 1000


async def test_dispatch_unknown_call_and_livekit_error(factory: Factory) -> None:
    fake = FakeLiveKit()
    rooms = manager(factory, fake)
    with pytest.raises(DispatchFailed, match="call not found"):
        await rooms.dispatch_agent("call-nope", "nope")
    call = await make_call(factory)
    fake.fail["create_dispatch"] = LiveKitError("create_dispatch", code="unavailable", status=503)
    with pytest.raises(DispatchFailed) as exc:
        await rooms.dispatch_agent(call.room_name, call.id)
    assert "unavailable" in str(exc.value)


async def test_dispatch_missing_profile(factory: Factory) -> None:
    call = await make_call(factory)
    async with factory() as s, s.begin():
        profile = await s.get(AgentProfile, "default")
        assert profile is not None
        await s.delete(profile)
    with pytest.raises(DispatchFailed, match="profile"):
        await manager(factory, FakeLiveKit()).dispatch_agent(call.room_name, call.id)


async def test_manager_satisfies_room_manager_protocol(factory: Factory) -> None:
    rooms: RoomManager = manager(factory, FakeLiveKit())
    assert rooms is not None


async def test_dispatch_failure_fails_the_call_and_deletes_the_room(factory: Factory) -> None:
    """CallService + real manager (fake client): provider problems make start_call fail cleanly."""
    fake = FakeLiveKit()
    channels = ChannelRegistry("test")
    channels.register(WebChannel())
    settings = make_settings(stt_model="")
    service = CallService(
        factory, channels, settings, rooms=LiveKitRoomManager(fake, factory, settings)
    )
    with pytest.raises(RoomFailed):
        await service.start_call(channel="web", user_id="U1", conversation_id=None, reason=None)
    assert fake.rooms == {}  # created, then deleted: no orphan room
    assert len(fake.deleted) == 1
    assert fake.dispatches == []
    async with factory() as s:
        statuses = list(await s.scalars(select(Call.status)))
    assert statuses == ["failed"]


# ------------------------------------------------------------------ join token


def decode(token: str) -> dict[str, Any]:
    return jwt.decode(token, LK_SECRET, algorithms=["HS256"], issuer=LK_KEY)


async def test_join_token_claims(factory: Factory) -> None:
    call = await make_call(factory)
    settings = make_settings()
    minted = mint_join_token(settings, call, T0, name="Alice")
    assert minted.identity == f"user-{call.id}" == user_identity(call.id)
    assert minted.room_name == call.room_name
    assert minted.expires_at == T0 + JOIN_TOKEN_TTL == T0 + timedelta(minutes=5)

    claims = lk_api.TokenVerifier(LK_KEY, LK_SECRET).verify(minted.token)
    assert claims.identity == minted.identity
    assert claims.name == "Alice"
    video = claims.video
    assert video is not None
    assert video.room_join is True
    assert video.room == call.room_name
    assert video.can_publish is True
    assert video.can_subscribe is True
    assert video.can_publish_data is False
    assert video.can_publish_sources == ["microphone"]
    # No admin, create, list, record, agent or hidden grant slipped in.
    for field in (
        "room_create",
        "room_list",
        "room_record",
        "room_admin",
        "ingress_admin",
        "hidden",
        "recorder",
        "agent",
        "can_update_own_metadata",
    ):
        assert not getattr(video, field), field
    assert claims.sip is None and claims.agent is None and claims.inference is None

    raw = decode(minted.token)
    assert raw["exp"] - raw["nbf"] == 300
    assert raw["iss"] == LK_KEY
    assert set(raw) <= {"sub", "iss", "nbf", "exp", "video", "name"}
    assert LK_SECRET not in minted.token


async def test_join_token_without_name_and_other_secret_fails(factory: Factory) -> None:
    call = await make_call(factory)
    minted = mint_join_token(make_settings(), call, T0)
    assert "name" not in decode(minted.token)
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(minted.token, "x" * 40, algorithms=["HS256"], issuer=LK_KEY)


async def test_join_token_custom_ttl_and_validation(factory: Factory) -> None:
    call = await make_call(factory)
    minted = mint_join_token(make_settings(), call, T0, ttl=timedelta(seconds=30))
    raw = decode(minted.token)
    assert raw["exp"] - raw["nbf"] == 30
    with pytest.raises(ValueError):
        mint_join_token(make_settings(), call, T0, ttl=timedelta(0))


async def test_tokens_are_per_room(factory: Factory) -> None:
    a = await make_call(factory)
    b = await make_call(factory)
    video_a = lk_api.TokenVerifier(LK_KEY, LK_SECRET).verify(
        mint_join_token(make_settings(), a, T0).token
    )
    assert video_a.video is not None and video_a.video.room == a.room_name != b.room_name


# ------------------------------------------------------------------ real client vs a Twirp stub


class StubServer:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, str], bytes]] = []
        self.responses: dict[str, tuple[int, bytes]] = {}

    async def handle(self, request: web.Request) -> web.Response:
        body = await request.read()
        method = request.path.rsplit("/", 1)[-1]
        self.requests.append((request.path, dict(request.headers), body))
        status, payload = self.responses.get(method, (200, b""))
        if status != 200:
            return web.Response(status=status, body=payload, content_type="application/json")
        return web.Response(body=payload, content_type="application/protobuf")


@pytest.fixture
async def stub() -> AsyncIterator[tuple[StubServer, RealLiveKitClient]]:
    state = StubServer()
    app = web.Application()
    app.router.add_post("/twirp/{svc}/{method}", state.handle)
    server = TestServer(app)
    await server.start_server()
    client = RealLiveKitClient(str(server.make_url("")).replace("http", "ws"), LK_KEY, LK_SECRET)
    yield state, client
    await client.aclose()
    await server.close()


def bearer_claims(headers: dict[str, str]) -> dict[str, Any]:
    token = headers["Authorization"].removeprefix("Bearer ")
    return decode(token)


async def test_real_client_create_room_request(stub: tuple[StubServer, RealLiveKitClient]) -> None:
    state, client = stub
    state.responses["CreateRoom"] = (200, Room(name="call-1").SerializeToString())
    await client.create_room(
        name="call-1", empty_timeout=120, departure_timeout=10, max_participants=2
    )
    path, headers, body = state.requests[0]
    assert path.endswith("RoomService/CreateRoom")
    req = CreateRoomRequest.FromString(body)
    assert (req.name, req.empty_timeout, req.departure_timeout, req.max_participants) == (
        "call-1",
        120,
        10,
        2,
    )
    assert bearer_claims(headers)["video"]["roomCreate"] is True


async def test_real_client_delete_404_is_not_found(
    stub: tuple[StubServer, RealLiveKitClient],
) -> None:
    state, client = stub
    state.responses["DeleteRoom"] = (
        404,
        b'{"code":"not_found","msg":"requested room does not exist"}',
    )
    with pytest.raises(LiveKitNotFound) as exc:
        await client.delete_room("call-1")
    assert exc.value.status == 404
    assert DeleteRoomRequest.FromString(state.requests[0][2]).room == "call-1"
    # Through the manager the same 404 is silent.
    rooms = LiveKitRoomManager(client, None, make_settings())  # type: ignore[arg-type]
    await rooms.delete_room("call-1")


async def test_real_client_server_error_has_no_message(
    stub: tuple[StubServer, RealLiveKitClient],
) -> None:
    state, client = stub
    state.responses["DeleteRoom"] = (403, b'{"code":"permission_denied","msg":"leak-me"}')
    with pytest.raises(LiveKitError) as exc:
        await client.delete_room("call-1")
    assert not isinstance(exc.value, LiveKitNotFound)
    assert exc.value.code == "permission_denied"
    assert "leak-me" not in str(exc.value)


async def test_real_client_list_and_dispatch(stub: tuple[StubServer, RealLiveKitClient]) -> None:
    state, client = stub
    state.responses["ListRooms"] = (
        200,
        ListRoomsResponse(rooms=[Room(name="call-a")]).SerializeToString(),
    )
    state.responses["CreateDispatch"] = (200, AgentDispatch(id="AD_1").SerializeToString())
    assert await client.list_room_names(["call-a", "call-b"]) == {"call-a"}
    assert ListRoomsRequest.FromString(state.requests[0][2]).names == ["call-a", "call-b"]
    assert await client.create_dispatch(room="call-a", agent_name="voice-agent", metadata="{}") == (
        "AD_1"
    )
    req = CreateAgentDispatchRequest.FromString(state.requests[1][2])
    assert (req.agent_name, req.room, req.metadata) == ("voice-agent", "call-a", "{}")
    claims = bearer_claims(state.requests[1][1])
    assert claims["video"]["roomAdmin"] is True and claims["video"]["room"] == "call-a"


async def test_real_client_unreachable_maps_to_livekit_error() -> None:
    client = RealLiveKitClient("ws://127.0.0.1:1", LK_KEY, LK_SECRET)
    try:
        with pytest.raises(LiveKitError) as exc:
            await client.delete_room("call-1")
        assert not isinstance(exc.value, LiveKitNotFound)
        assert LK_SECRET not in str(exc.value)
    finally:
        await client.aclose()


async def test_real_client_aclose_is_idempotent_and_reusable() -> None:
    client = RealLiveKitClient("ws://127.0.0.1:1", LK_KEY, LK_SECRET)
    await client.aclose()  # never used: nothing to close
    with pytest.raises(LiveKitError):
        await client.list_room_names(["a"])
    await client.aclose()
    await client.aclose()


def test_map_error_non_twirp() -> None:
    err = _map_error("x", TimeoutError())
    assert isinstance(err, LiveKitError) and err.code == "TimeoutError" and err.status is None
    assert isinstance(err, Exception) and not isinstance(err, DomainError)


async def test_no_dispatch_after_a_terminal_transition(factory: Factory) -> None:
    call = await make_call(factory)
    async with factory() as s, s.begin():
        row = await s.get(Call, call.id)
        assert row is not None
        row.status = "missed"
    fake = FakeLiveKit()
    with pytest.raises(DispatchFailed, match="not live"):
        await manager(factory, fake).dispatch_agent(call.room_name, call.id)
    assert fake.dispatches == []
