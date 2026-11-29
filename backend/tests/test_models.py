import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from voicelab.core.models import (
    TERMINAL_STATUSES,
    Base,
    Call,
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
    await session.commit()
    await session.execute(delete(Call).where(Call.id == call.id))
    await session.commit()
    assert not (await session.execute(select(TranscriptTurn))).scalars().all()
    assert not (await session.execute(select(JoinKey))).scalars().all()


def test_enums_and_terminal_statuses() -> None:
    assert {k.value for k in ProviderKind} == {"llm", "stt", "tts"}
    assert CallStatus.RINGING not in TERMINAL_STATUSES
    assert CallStatus.ACTIVE not in TERMINAL_STATUSES
    assert CallStatus.COMPLETED in TERMINAL_STATUSES


def test_key_hash_is_unique_constraint() -> None:
    assert JoinKey.__table__.c.key_hash.unique
