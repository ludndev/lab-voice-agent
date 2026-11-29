"""Call lifecycle: state machine, single-use join keys and the `CallsPort` implementation.

No FastAPI and no chat SDK here. Functions that take an `AsyncSession` never commit: the caller
owns the transaction. The compare-and-set statements below must be the FIRST statement of their
transaction (on SQLite a read followed by a write can fail with SQLITE_BUSY_SNAPSHOT, which
`busy_timeout` does not retry).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import re
import secrets
import unicodedata
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlencode

import structlog
from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voicelab.channels.base import StartedCall
from voicelab.core.channels import ChannelRegistry
from voicelab.core.config import Settings
from voicelab.core.errors import (
    CallNotFound,
    ChannelFailed,
    InvalidTransition,
    JoinKeyExpired,
    JoinKeyInvalid,
    JoinKeyUsed,
    RoomFailed,
    UserNotAllowed,
)
from voicelab.core.models import (
    TERMINAL_STATUSES,
    Call,
    CallEvent,
    CallStatus,
    JoinKey,
    new_id,
    utcnow,
)

log = structlog.get_logger("voicelab.core.calls")

Clock = Callable[[], datetime]

ALLOWED_TRANSITIONS: dict[CallStatus, frozenset[CallStatus]] = {
    CallStatus.RINGING: frozenset(
        {CallStatus.ACTIVE, CallStatus.MISSED, CallStatus.REJECTED, CallStatus.FAILED}
    ),
    CallStatus.ACTIVE: frozenset({CallStatus.COMPLETED, CallStatus.FAILED}),
    CallStatus.COMPLETED: frozenset(),
    CallStatus.MISSED: frozenset(),
    CallStatus.REJECTED: frozenset(),
    CallStatus.FAILED: frozenset(),
}
_LIVE = [CallStatus.RINGING.value, CallStatus.ACTIVE.value]

JOIN_KEY_TTL = timedelta(minutes=5)
JOIN_KEY_BYTES = 32  # 256 bits of entropy
MAX_KEY_LENGTH = 512  # longer client input is rejected before hashing
REASON_MAX_LENGTH = 200
REGISTER_TIMEOUT_S = 10.0
CALL_TITLE = "Appel vocal"


# --------------------------------------------------------------------------- state machine


async def transition(
    session: AsyncSession,
    call_id: str,
    to: CallStatus,
    *,
    event_type: str,
    payload: dict[str, Any] | None = None,
    now: datetime,
    idempotent: bool = False,
) -> bool:
    """Atomically move a call to `to` and record a `CallEvent` in the same transaction.

    Compare-and-set: `UPDATE call SET status=:to ... WHERE id=:id AND status IN (:allowed_from)`.
    When two transitions race, the database serialises the row write and the loser matches no
    row, so exactly one wins. Sets `started_at` on `active`; sets `ended_at` and `duration_s` on
    terminal states (`duration_s` = whole seconds since `started_at`, or 0 if never started) and
    expires the call's unused join keys.

    Returns True when applied. Raises `InvalidTransition` for an illegal move and `CallNotFound`
    for an unknown id. With `idempotent=True`, a call that is ALREADY in `to` returns False
    without writing anything (used for webhook/button replays); other illegal moves still raise.
    """
    to = CallStatus(to)
    allowed_from = [s.value for s, targets in ALLOWED_TRANSITIONS.items() if to in targets]
    row = None
    if allowed_from:
        values: dict[str, Any] = {"status": to.value}
        if to is CallStatus.ACTIVE:
            values["started_at"] = now
        if to in TERMINAL_STATUSES:
            values["ended_at"] = now
        result = await session.execute(
            update(Call)
            .where(Call.id == call_id, Call.status.in_(allowed_from))
            .values(**values)
            .returning(Call.id)
            .execution_options(synchronize_session=False)
        )
        row = result.first()
    if row is None:
        current = await session.scalar(select(Call.status).where(Call.id == call_id))
        if current is None:
            raise CallNotFound()
        if idempotent and current == to.value:
            return False
        raise InvalidTransition(current, to.value)

    event_payload: dict[str, Any] = {**(payload or {}), "status": to.value}
    if to in TERMINAL_STATUSES:
        started_at = await session.scalar(select(Call.started_at).where(Call.id == call_id))
        duration = 0 if started_at is None else max(0, int((now - started_at).total_seconds()))
        await session.execute(
            update(Call)
            .where(Call.id == call_id)
            .values(duration_s=duration)
            .execution_options(synchronize_session=False)
        )
        # Keys die with the call: an unused key now reads as expired.
        await session.execute(
            update(JoinKey)
            .where(JoinKey.call_id == call_id, JoinKey.used_at.is_(None), JoinKey.expires_at > now)
            .values(expires_at=now)
            .execution_options(synchronize_session=False)
        )
        event_payload["duration_s"] = duration
    session.add(CallEvent(call_id=call_id, type=event_type, payload=event_payload, at=now))
    await session.flush()
    log.info("call_transition", call_id=call_id, status=to.value, event_type=event_type)
    return True


# --------------------------------------------------------------------------- join keys


def hash_join_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


async def issue_join_key(
    session: AsyncSession, call_id: str, *, now: datetime, ttl: timedelta = JOIN_KEY_TTL
) -> str:
    """Create a join key valid until `now + ttl`. Returns the clear key ONCE: only its SHA-256
    hash (hex) is stored. 256 bits of entropy, so a plain hash is enough (no salt/KDF needed)."""
    key = secrets.token_urlsafe(JOIN_KEY_BYTES)
    session.add(JoinKey(call_id=call_id, key_hash=hash_join_key(key), expires_at=now + ttl))
    await session.flush()
    return key


async def consume_join_key(session: AsyncSession, call_id: str, key: str, *, now: datetime) -> None:
    """Atomically consume a join key (single use), or raise a `JoinKeyError`.

    One statement decides: `UPDATE join_key SET used_at=:now WHERE key_hash=:h AND call_id=:id AND
    used_at IS NULL AND expires_at > :now AND <call is ringing/active>`. Among concurrent
    attempts exactly one matches. On failure the row is read only to classify the outcome:
    `JoinKeyInvalid` (unknown key or wrong call), `JoinKeyUsed`, `JoinKeyExpired` (also for a key
    of a call that is already terminal). The API maps all three to HTTP 410.
    """
    if not key or len(key) > MAX_KEY_LENGTH:
        raise JoinKeyInvalid()
    try:
        key_hash = hash_join_key(key)
    except UnicodeEncodeError:
        raise JoinKeyInvalid() from None
    live_call = exists().where(Call.id == JoinKey.call_id, Call.status.in_(_LIVE))
    result = await session.execute(
        update(JoinKey)
        .where(
            JoinKey.key_hash == key_hash,
            JoinKey.call_id == call_id,
            JoinKey.used_at.is_(None),
            JoinKey.expires_at > now,
            live_call,
        )
        .values(used_at=now)
        .returning(JoinKey.id)
        .execution_options(synchronize_session=False)
    )
    if result.first() is not None:
        return
    row = (
        await session.execute(
            select(JoinKey.call_id, JoinKey.used_at, JoinKey.expires_at).where(
                JoinKey.key_hash == key_hash
            )
        )
    ).first()
    # The hash is unique, so this lookup does not depend on secret-dependent comparisons in
    # Python; the call id check below is constant-time anyway.
    if row is None or not hmac.compare_digest(row.call_id.encode(), call_id.encode()):
        raise JoinKeyInvalid()
    if row.used_at is not None:
        raise JoinKeyUsed()
    raise JoinKeyExpired()


# --------------------------------------------------------------------------- helpers


_CONTROL = re.compile(r"[\s\x00-\x1f\x7f-\x9f]+")


def sanitize_reason(reason: str | None) -> str | None:
    """Drop control and format characters, collapse whitespace, cap the length. None if empty."""
    if reason is None:
        return None
    cleaned = "".join(
        " " if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") else c for c in reason
    )
    cleaned = _CONTROL.sub(" ", cleaned).strip()
    return cleaned[:REASON_MAX_LENGTH].rstrip() or None


def build_join_url(public_base_url: str, call_id: str, key: str) -> str:
    query = urlencode({"id": call_id, "k": key})
    return f"{public_base_url.rstrip('/')}/join/?{query}"


class RoomManager(Protocol):
    """Media room operations. T-039 provides the LiveKit implementation."""

    async def create_room(self, room_name: str) -> None: ...

    async def delete_room(self, room_name: str) -> None: ...

    async def dispatch_agent(self, room_name: str, call_id: str) -> None: ...


class LifecyclePort(Protocol):
    """What `CallService` needs from `lifecycle.CallLifecycle` (kept here to avoid an import
    cycle): finish a call and run its side effects (room delete, channel end)."""

    async def finish_call(
        self,
        call_id: str,
        to: CallStatus,
        *,
        event_type: str,
        payload: dict[str, Any] | None = None,
        background: bool = False,
    ) -> bool: ...


class NoopRoomManager:
    async def create_room(self, room_name: str) -> None:
        return None

    async def delete_room(self, room_name: str) -> None:
        return None

    async def dispatch_agent(self, room_name: str, call_id: str) -> None:
        return None


# --------------------------------------------------------------------------- service


class CallService:
    """Implements `channels.base.CallsPort`."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        channels: ChannelRegistry,
        settings: Settings,
        *,
        rooms: RoomManager | None = None,
        lifecycle: LifecyclePort | None = None,
        clock: Clock = utcnow,
    ) -> None:
        self._sessions = session_factory
        self._channels = channels
        self._settings = settings
        self._rooms: RoomManager = rooms or NoopRoomManager()
        # When set, rejection and failure go through the lifecycle (one path: room delete AND
        # channel end). Otherwise the service only deletes the room itself.
        self._lifecycle = lifecycle
        self._clock = clock

    def is_user_allowed(self, *, channel: str, user_id: str) -> bool:
        """`slack`: only ids listed in SLACK_ALLOWED_USER_IDS (an empty list allows nobody).
        `web`: any user outside production. Any other channel: refused."""
        if channel == "slack":
            return user_id in self._settings.slack_allowed_user_ids
        if channel == "web":
            return self._settings.app_env != "prod"
        return False

    async def start_call(
        self,
        *,
        channel: str,
        user_id: str,
        conversation_id: str | None,
        reason: str | None,
    ) -> StartedCall:
        adapter = self._channels.get(channel)
        if not user_id or len(user_id) > 64:
            raise UserNotAllowed("invalid user id")
        if not self.is_user_allowed(channel=channel, user_id=user_id):
            raise UserNotAllowed()
        now = self._clock()
        call_id = new_id()
        room_name = f"call-{call_id}"
        clean_reason = sanitize_reason(reason)
        async with self._sessions() as session, session.begin():
            session.add(
                Call(
                    id=call_id,
                    status=CallStatus.RINGING.value,
                    channel=channel,
                    channel_user_id=user_id,
                    channel_conversation_id=conversation_id,
                    room_name=room_name,
                    reason=clean_reason,
                    created_at=now,
                )
            )
            await session.flush()
            key = await issue_join_key(session, call_id, now=now)
            # No key and no join_url in events or logs.
            session.add(
                CallEvent(
                    call_id=call_id,
                    type="call.created",
                    payload={"channel": channel, "has_reason": clean_reason is not None},
                    at=now,
                )
            )
        log.info("call_created", call_id=call_id, channel=channel)

        try:
            await self._rooms.create_room(room_name)
        except Exception as exc:
            await self._fail(call_id, "room", exc)
            raise RoomFailed() from None
        try:
            await self._rooms.dispatch_agent(room_name, call_id)
        except Exception as exc:
            await self._fail(call_id, "dispatch", exc)
            raise RoomFailed() from None

        join_url = build_join_url(self._settings.public_base_url, call_id, key)
        try:
            async with asyncio.timeout(REGISTER_TIMEOUT_S):
                channel_call_id = await adapter.register_call(
                    call_id=call_id, join_url=join_url, title=CALL_TITLE, user_id=user_id
                )
        except Exception as exc:
            await self._fail(call_id, "register_call", exc)
            raise ChannelFailed() from None

        async with self._sessions() as session, session.begin():
            await session.execute(
                update(Call).where(Call.id == call_id).values(channel_call_id=channel_call_id)
            )
            session.add(
                CallEvent(
                    call_id=call_id,
                    type="channel.registered" if channel_call_id else "channel.fallback_mode",
                    payload={"has_channel_call_id": channel_call_id is not None},
                    at=self._clock(),
                )
            )
        return StartedCall(
            call_id=call_id,
            join_url=join_url,
            title=CALL_TITLE,
            channel_call_id=channel_call_id,
            reason=clean_reason,
        )

    async def mark_rejected(self, *, channel_call_id: str, user_id: str | None) -> None:
        """ringing -> rejected. Idempotent: an unknown id, a terminal call or a call that is no
        longer ringing is a no-op. A `user_id` that is not the call's recipient is ignored."""
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(Call.id, Call.channel_user_id, Call.room_name)
                    .where(
                        Call.channel_call_id == channel_call_id,
                        Call.status == CallStatus.RINGING.value,
                    )
                    .order_by(Call.created_at.desc())
                    .limit(1)
                )
            ).first()
        if row is None:
            return
        if user_id is not None and user_id != row.channel_user_id:
            log.warning("reject_ignored_wrong_user", call_id=row.id)
            return
        if self._lifecycle is not None:
            # One path: transition, then room delete and channel end in the background.
            await self._lifecycle.finish_call(
                row.id,
                CallStatus.REJECTED,
                event_type="call.rejected",
                payload={"by": user_id},
                background=True,
            )
            return
        async with self._sessions() as session, session.begin():
            try:
                applied = await transition(
                    session,
                    row.id,
                    CallStatus.REJECTED,
                    event_type="call.rejected",
                    payload={"by": user_id},
                    now=self._clock(),
                    idempotent=True,
                )
            except InvalidTransition:
                return  # lost a race with another transition
        if applied:
            await self._delete_room(row.room_name, row.id)

    async def _fail(self, call_id: str, stage: str, exc: BaseException) -> None:
        """Mark the call failed with an explicit event. Only the exception class is recorded."""
        payload = {"stage": stage, "error": type(exc).__name__}
        if self._lifecycle is not None:
            # No channel call exists yet at these stages: only the room is cleaned.
            await self._lifecycle.finish_call(
                call_id,
                CallStatus.FAILED,
                event_type="call.failed",
                payload=payload,
                background=True,
            )
            return
        async with self._sessions() as session, session.begin():
            with contextlib.suppress(InvalidTransition):
                await transition(
                    session,
                    call_id,
                    CallStatus.FAILED,
                    event_type="call.failed",
                    payload=payload,
                    now=self._clock(),
                )
        await self._delete_room(f"call-{call_id}", call_id)

    async def _delete_room(self, room_name: str, call_id: str) -> None:
        try:
            await self._rooms.delete_room(room_name)
        except Exception as exc:
            log.warning("room_delete_failed", call_id=call_id, error=type(exc).__name__)
