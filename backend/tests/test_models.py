import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from voicelab.core.models import (
    TERMINAL_STATUSES,
    AgentProfile,
    Base,
    Call,
    CallEvent,
    CallStatus,
    JoinKey,
    ProviderKind,
    TranscriptTurn,
)


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s
    await engine.dispose()


async def test_call_roundtrip_defaults(session: AsyncSession) -> None:
    call = Call(channel_user_id="U1", room_name="call-x")
    session.add(call)
    await session.commit()
    row = (await session.execute(select(Call))).scalar_one()
    assert row.status == CallStatus.RINGING.value
    assert len(row.id) == 26  # ULID
    assert row.created_at is not None


async def test_cascade_delete_removes_children(session: AsyncSession) -> None:
    # SQLite only enforces foreign keys (and thus ON DELETE CASCADE) with this pragma:
    # the real engine in core/db.py must enable it on every connection (T-020).
    await session.execute(text("PRAGMA foreign_keys=ON"))
    call = Call(channel_user_id="U1", room_name="call-x")
    session.add(call)
    await session.flush()
    session.add(TranscriptTurn(call_id=call.id, role="user", text="bonjour", at_ms=10))
    session.add(JoinKey(call_id=call.id, key_hash="h" * 64, expires_at=call.created_at))
    session.add(CallEvent(call_id=call.id, type="t"))
    await session.commit()
    await session.execute(delete(Call).where(Call.id == call.id))
    await session.commit()
    assert not (await session.execute(select(TranscriptTurn))).scalars().all()
    assert not (await session.execute(select(JoinKey))).scalars().all()
    assert not (await session.execute(select(CallEvent))).scalars().all()


def test_enums_and_terminal_statuses() -> None:
    assert {k.value for k in ProviderKind} == {"llm", "stt", "tts"}
    assert CallStatus.RINGING not in TERMINAL_STATUSES
    assert CallStatus.ACTIVE not in TERMINAL_STATUSES
    assert CallStatus.COMPLETED in TERMINAL_STATUSES


def test_key_hash_is_unique_constraint() -> None:
    assert JoinKey.__table__.c.key_hash.unique


async def test_datetimes_roundtrip_utc_aware(session: AsyncSession) -> None:
    from datetime import timedelta

    from voicelab.core.models import utcnow

    key_expiry = utcnow() + timedelta(minutes=5)
    call = Call(channel_user_id="U1", room_name="call-x")
    session.add(call)
    await session.flush()
    session.add(JoinKey(call_id=call.id, key_hash="k" * 64, expires_at=key_expiry))
    await session.commit()
    session.expunge_all()
    row = (await session.execute(select(JoinKey))).scalar_one()
    assert row.expires_at.tzinfo is not None
    assert row.expires_at.utcoffset() == timedelta(0)
    assert row.expires_at > utcnow()  # would raise TypeError with naive datetimes
    assert row.expires_at == key_expiry


async def test_naive_datetime_is_rejected(session: AsyncSession) -> None:
    from datetime import datetime

    session.add(Call(channel_user_id="U1", room_name="r", created_at=datetime(2026, 1, 1)))
    with pytest.raises(Exception, match="naive datetime"):
        await session.commit()


async def test_json_columns_track_in_place_mutation(session: AsyncSession) -> None:
    profile = AgentProfile(id="default", name="n", system_prompt="p", greeting="g", tools=[])
    call = Call(channel_user_id="U1", room_name="r")
    session.add_all([profile, call])
    await session.flush()
    event = CallEvent(call_id=call.id, type="t", payload={})
    session.add(event)
    await session.commit()
    profile.tools.append("end_call")
    event.payload["k"] = "v"
    await session.commit()
    session.expunge_all()
    assert (await session.get(AgentProfile, "default")).tools == ["end_call"]  # type: ignore[union-attr]
    assert (await session.execute(select(CallEvent))).scalar_one().payload == {"k": "v"}


async def test_updated_at_refreshes_on_update(session: AsyncSession) -> None:
    from datetime import timedelta

    profile = AgentProfile(id="default", name="n", system_prompt="p", greeting="g")
    session.add(profile)
    await session.commit()
    old = profile.updated_at
    profile.updated_at = old - timedelta(hours=1)
    await session.commit()
    profile.name = "changed"
    await session.commit()
    await session.refresh(profile)
    assert profile.updated_at > old - timedelta(minutes=1)
