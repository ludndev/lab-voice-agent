"""LiveKit integration: server API client, room manager, agent dispatch and join tokens.

No FastAPI and no chat SDK here. The server API is reached through a thin `LiveKitClient`
Protocol so tests can use a fake; `RealLiveKitClient` wraps `livekit.api.LiveKitAPI`.

Nothing secret is logged or put in an error message: errors carry the operation name, the
Twirp error code and the HTTP status only.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

import aiohttp
import structlog
from livekit import api as lk_api
from livekit.protocol.agent_dispatch import CreateAgentDispatchRequest
from livekit.protocol.room import CreateRoomRequest, DeleteRoomRequest, ListRoomsRequest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voicelab.core.config import Settings
from voicelab.core.errors import DispatchFailed, RoomFailed
from voicelab.core.models import AgentProfile, Call, CallStatus
from voicelab.core.providers.factory import ProviderBuildError, resolve_all
from voicelab.core.services.calls import sanitize_reason

log = structlog.get_logger("voicelab.core.livekit")

AGENT_NAME = "voice-agent"
"""Name the worker registers with (explicit dispatch only: no automatic dispatch)."""

DISPATCH_METADATA_VERSION = 1
# LiveKit docs: "The metadata field is a string, limited to 512 KiB." (agent dispatch page).
MAX_DISPATCH_METADATA_BYTES = 512 * 1024

# Room options (seconds). `empty_timeout`: backstop if nobody ever joins (the 60 s missed timer
# deletes the room first). `departure_timeout`: close the room 10 s after the last participant
# leaves (build brief section 6). `max_participants=1`: LiveKit does NOT count agent-kind
# participants (checked on server v1.13.11), so 1 admits the agent plus ONE human identity; a
# reconnect with the same identity works and a third identity is refused.
ROOM_EMPTY_TIMEOUT_S = 120
ROOM_DEPARTURE_TIMEOUT_S = 10
ROOM_MAX_PARTICIPANTS = 1

REQUEST_TIMEOUT_S = 10.0

JOIN_TOKEN_TTL = timedelta(minutes=5)
USER_IDENTITY_PREFIX = "user-"
MICROPHONE_SOURCE = "microphone"


# --------------------------------------------------------------------------- client


class LiveKitError(Exception):
    """A LiveKit server API call failed. Never carries a server message or a credential."""

    def __init__(self, operation: str, *, code: str = "unknown", status: int | None = None) -> None:
        super().__init__(f"livekit {operation} failed (code={code}, status={status})")
        self.operation = operation
        self.code = code
        self.status = status


class LiveKitNotFound(LiveKitError):
    """The room (or dispatch) does not exist (HTTP 404 / Twirp `not_found`)."""


class LiveKitClient(Protocol):
    """The few server API calls this project needs."""

    async def create_room(
        self, *, name: str, empty_timeout: int, departure_timeout: int, max_participants: int
    ) -> None: ...

    async def delete_room(self, name: str) -> None:
        """Raises `LiveKitNotFound` when the room does not exist."""
        ...

    async def list_room_names(self, names: Sequence[str]) -> set[str]: ...

    async def create_dispatch(self, *, room: str, agent_name: str, metadata: str) -> str: ...

    async def aclose(self) -> None: ...


_TRANSPORT_ERRORS = (lk_api.TwirpError, aiohttp.ClientError, TimeoutError)


def _map_error(operation: str, exc: BaseException) -> LiveKitError:
    if isinstance(exc, lk_api.TwirpError):
        cls = LiveKitNotFound if exc.status == 404 or exc.code == "not_found" else LiveKitError
        return cls(operation, code=exc.code, status=exc.status)
    return LiveKitError(operation, code=type(exc).__name__)


class RealLiveKitClient:
    """`livekit.api.LiveKitAPI` with ONE shared aiohttp session, created on first use (inside
    the running loop) and closed by `aclose()`."""

    def __init__(self, url: str, api_key: str, api_secret: str) -> None:
        self._url = url
        self._key = api_key
        self._secret = api_secret
        self._api: lk_api.LiveKitAPI | None = None
        self._lock = asyncio.Lock()

    async def _client(self) -> lk_api.LiveKitAPI:
        async with self._lock:
            if self._api is None:
                self._api = lk_api.LiveKitAPI(
                    self._url,
                    self._key,
                    self._secret,
                    timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_S),
                    failover=False,  # self-hosted server: no regional failover
                )
            return self._api

    async def create_room(
        self, *, name: str, empty_timeout: int, departure_timeout: int, max_participants: int
    ) -> None:
        client = await self._client()
        try:
            await client.room.create_room(
                CreateRoomRequest(
                    name=name,
                    empty_timeout=empty_timeout,
                    departure_timeout=departure_timeout,
                    max_participants=max_participants,
                )
            )
        except _TRANSPORT_ERRORS as exc:
            raise _map_error("create_room", exc) from None

    async def delete_room(self, name: str) -> None:
        client = await self._client()
        try:
            await client.room.delete_room(DeleteRoomRequest(room=name))
        except _TRANSPORT_ERRORS as exc:
            raise _map_error("delete_room", exc) from None

    async def list_room_names(self, names: Sequence[str]) -> set[str]:
        client = await self._client()
        try:
            res = await client.room.list_rooms(ListRoomsRequest(names=list(names)))
        except _TRANSPORT_ERRORS as exc:
            raise _map_error("list_rooms", exc) from None
        return {room.name for room in res.rooms}

    async def create_dispatch(self, *, room: str, agent_name: str, metadata: str) -> str:
        client = await self._client()
        try:
            dispatch = await client.agent_dispatch.create_dispatch(
                CreateAgentDispatchRequest(agent_name=agent_name, room=room, metadata=metadata)
            )
        except _TRANSPORT_ERRORS as exc:
            raise _map_error("create_dispatch", exc) from None
        return str(dispatch.id)

    async def aclose(self) -> None:
        async with self._lock:
            api, self._api = self._api, None
        if api is not None:
            await api.aclose()


# --------------------------------------------------------------------------- dispatch metadata


async def build_dispatch_metadata(
    session: AsyncSession, settings: Settings, call_id: str
) -> dict[str, Any]:
    """Metadata of the explicit dispatch, built NOW from the database (never cached).

    Contains the call id, the sanitised reason, the language, the profile subset the worker needs
    and the resolved providers (`ResolvedProviderSet.to_dispatch_metadata()`, no API key). Never
    the join key, the join URL or any credential. Raises `DispatchFailed` (non-secret reason)
    when the call or profile is missing or when the provider set cannot be built.
    """
    call = await session.get(Call, call_id, populate_existing=True)
    if call is None:
        raise DispatchFailed("call not found")
    if call.status not in (CallStatus.RINGING.value, CallStatus.ACTIVE.value):
        raise DispatchFailed("call is not live")
    profile = await session.get(AgentProfile, "default", populate_existing=True)
    if profile is None:
        raise DispatchFailed("agent profile is missing")
    try:
        providers = await resolve_all(session, settings, profile.language)
    except ProviderBuildError:
        raise DispatchFailed("provider configuration is invalid") from None
    problems = providers.problems()
    if problems:
        # Messages never contain values or keys (see ResolvedEndpoint.problems).
        raise DispatchFailed("provider configuration is incomplete: " + "; ".join(problems))
    return {
        "version": DISPATCH_METADATA_VERSION,
        "call_id": call.id,
        "reason": sanitize_reason(call.reason),
        "language": providers.language,
        "agent": {
            "system_prompt": profile.system_prompt,
            "greeting": profile.greeting,
            "max_duration_s": profile.max_duration_s,
            "tools": list(profile.tools or []),
        },
        "providers": providers.to_dispatch_metadata(),
    }


def encode_dispatch_metadata(metadata: dict[str, Any]) -> str:
    """Compact JSON. Too large is refused (never truncated: a cut JSON would be unreadable)."""
    text = json.dumps(metadata, ensure_ascii=False, separators=(",", ":"))
    if len(text.encode("utf-8")) > MAX_DISPATCH_METADATA_BYTES:
        raise DispatchFailed("dispatch metadata exceeds the LiveKit size limit")
    return text


# --------------------------------------------------------------------------- room manager


class LiveKitRoomManager:
    """Implements `calls.RoomManager` over a `LiveKitClient`."""

    def __init__(
        self,
        client: LiveKitClient,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
    ) -> None:
        self._client = client
        self._sessions = session_factory
        self._settings = settings

    async def create_room(self, room_name: str) -> None:
        try:
            await self._client.create_room(
                name=room_name,
                empty_timeout=ROOM_EMPTY_TIMEOUT_S,
                departure_timeout=ROOM_DEPARTURE_TIMEOUT_S,
                max_participants=ROOM_MAX_PARTICIPANTS,
            )
        except LiveKitError as exc:
            raise RoomFailed(f"room creation failed ({exc.code})") from None

    async def delete_room(self, room_name: str) -> None:
        """Idempotent: a room that does not exist is fine."""
        try:
            await self._client.delete_room(room_name)
        except LiveKitNotFound:
            return
        except LiveKitError as exc:
            raise RoomFailed(f"room deletion failed ({exc.code})") from None

    async def dispatch_agent(self, room_name: str, call_id: str) -> None:
        async with self._sessions() as session:
            metadata = await build_dispatch_metadata(session, self._settings, call_id)
        payload = encode_dispatch_metadata(metadata)
        try:
            await self._client.create_dispatch(
                room=room_name, agent_name=AGENT_NAME, metadata=payload
            )
        except LiveKitError as exc:
            raise DispatchFailed(f"LiveKit refused the dispatch ({exc.code})") from None
        log.info("agent_dispatched", call_id=call_id)

    async def existing_rooms(self, room_names: Sequence[str]) -> set[str] | None:
        """Names among `room_names` that still exist, or None when LiveKit cannot be reached
        (the caller must then assume nothing)."""
        if not room_names:
            return set()
        try:
            return await self._client.list_room_names(room_names)
        except LiveKitError:
            return None

    async def call_rooms(self) -> list[str] | None:
        """Every room named `call-*` (an empty `names` filter lists all rooms; LiveKit has no
        pagination there), or None when LiveKit cannot be reached."""
        try:
            names = await self._client.list_room_names([])
        except LiveKitError:
            return None
        return sorted(n for n in names if n.startswith("call-"))

    async def aclose(self) -> None:
        await self._client.aclose()


# --------------------------------------------------------------------------- join token


@dataclass(frozen=True)
class JoinToken:
    token: str
    identity: str
    room_name: str
    expires_at: datetime


def user_identity(call_id: str) -> str:
    """Stable identity of the human participant of a call: `user-<call_id>`. The call id is a
    ULID, opaque and free of personal data (LiveKit logs identities); a reconnect with the same
    identity replaces the previous connection of that call, which is what we want."""
    return f"{USER_IDENTITY_PREFIX}{call_id}"


def mint_join_token(
    settings: Settings,
    call: Call,
    now: datetime,
    *,
    name: str | None = None,
    ttl: timedelta = JOIN_TOKEN_TTL,
) -> JoinToken:
    """Short-lived access token to join `call.room_name` and nothing else.

    Grants: `room_join` for that room only, `can_subscribe` (hear the agent and read its
    transcription stream), `can_publish` limited to the microphone source, and NO
    `can_publish_data`: captions are published by the agent (text streams), the browser only
    reads them. TTL: 5 minutes by default; it only limits the initial connection (reconnects
    use refreshed tokens issued by the server). `now` dates `expires_at`; the JWT claims are
    stamped by the library with the system clock.
    """
    if ttl <= timedelta(0):
        raise ValueError("ttl must be positive")
    identity = user_identity(call.id)
    access = (
        lk_api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret.get_secret_value())
        .with_identity(identity)
        .with_ttl(ttl)
        .with_grants(
            lk_api.VideoGrants(
                room_join=True,
                room=call.room_name,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=False,
                can_publish_sources=[MICROPHONE_SOURCE],
            )
        )
    )
    if name:
        access = access.with_name(name)
    return JoinToken(
        token=access.to_jwt(),
        identity=identity,
        room_name=call.room_name,
        expires_at=now + ttl,
    )
