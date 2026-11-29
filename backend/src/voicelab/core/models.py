"""SQLAlchemy 2 ORM models. Single source of truth for the DB schema."""

from __future__ import annotations

import enum
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Dialect, ForeignKey, Integer, String, Text
from sqlalchemy.ext.mutable import MutableDict, MutableList
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator
from ulid import ULID


def new_id() -> str:
    return str(ULID())


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetimes on every backend.

    SQLite drops tzinfo on read, which would make comparisons with `utcnow()` raise
    (naive vs aware). This type stores UTC and always returns UTC-aware values.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime: use timezone-aware UTC values")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Base(DeclarativeBase):
    pass


class CallStatus(enum.StrEnum):
    RINGING = "ringing"
    ACTIVE = "active"
    COMPLETED = "completed"
    MISSED = "missed"
    REJECTED = "rejected"
    FAILED = "failed"


TERMINAL_STATUSES = frozenset(
    {CallStatus.COMPLETED, CallStatus.MISSED, CallStatus.REJECTED, CallStatus.FAILED}
)


class ProviderKind(enum.StrEnum):
    LLM = "llm"
    STT = "stt"
    TTS = "tts"


class ProviderPreset(enum.StrEnum):
    """Provider profiles of the build brief (section 6). Stored as plain text in `preset`."""

    CLOUD_START = "cloud-start"
    LOCAL = "local"
    MIXED = "mixed"
    CUSTOM = "custom"


class AgentProfile(Base):
    """Exactly one row (id == 'default')."""

    __tablename__ = "agent_profile"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default="default")
    name: Mapped[str] = mapped_column(String(100))
    language: Mapped[str] = mapped_column(String(8), default="fr")
    system_prompt: Mapped[str] = mapped_column(Text)
    greeting: Mapped[str] = mapped_column(Text)
    max_duration_s: Mapped[int] = mapped_column(Integer, default=600)
    tools: Mapped[list[str]] = mapped_column(MutableList.as_mutable(JSON), default=list)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class ProviderConfig(Base):
    """One row per ProviderKind. API keys are NEVER stored here (environment only)."""

    __tablename__ = "provider_config"

    kind: Mapped[str] = mapped_column(String(8), primary_key=True)
    preset: Mapped[str] = mapped_column(String(32), default="custom")
    base_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    voice: Mapped[str | None] = mapped_column(String(100), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)
    # Plain JSON, not MutableDict: a stored non-dict must load (readers tolerate it) and the
    # writer always assigns a whole new dict.
    last_test: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class Call(Base):
    __tablename__ = "call"

    id: Mapped[str] = mapped_column(String(26), primary_key=True, default=new_id)
    status: Mapped[str] = mapped_column(String(16), default=CallStatus.RINGING.value, index=True)
    channel: Mapped[str] = mapped_column(String(16), default="slack")
    channel_user_id: Mapped[str] = mapped_column(String(64))
    channel_conversation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    channel_call_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    room_name: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    duration_s: Mapped[int | None] = mapped_column(Integer, nullable=True)


class CallEvent(Base):
    __tablename__ = "call_event"

    id: Mapped[str] = mapped_column(String(26), primary_key=True, default=new_id)
    call_id: Mapped[str] = mapped_column(ForeignKey("call.id", ondelete="CASCADE"), index=True)
    type: Mapped[str] = mapped_column(String(48))
    payload: Mapped[dict[str, Any]] = mapped_column(MutableDict.as_mutable(JSON), default=dict)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class TranscriptTurn(Base):
    __tablename__ = "transcript_turn"

    id: Mapped[str] = mapped_column(String(26), primary_key=True, default=new_id)
    call_id: Mapped[str] = mapped_column(ForeignKey("call.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(8))  # "user" | "agent"
    text: Mapped[str] = mapped_column(Text)
    # milliseconds since Call.started_at
    at_ms: Mapped[int] = mapped_column(Integer)


class JoinKey(Base):
    """Single-use join key. Only the SHA-256 hash is stored."""

    __tablename__ = "join_key"

    id: Mapped[str] = mapped_column(String(26), primary_key=True, default=new_id)
    call_id: Mapped[str] = mapped_column(ForeignKey("call.id", ondelete="CASCADE"), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
