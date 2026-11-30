"""Transcript retention (T-034): delete the transcript turns of calls that ended too long ago.

`TRANSCRIPT_RETENTION_DAYS` (default 30): a call whose `ended_at` is more than that many days in
the past loses its `transcript_turn` rows. `0` means keep forever (never purge). Calls that are
not finished (`ringing`, `active`) and finished calls without `ended_at` are never touched. The
`call` row and its `call_event` rows stay (only the personal text goes), and one event
`transcript.purged` with the number of turns (never any text) is added to each purged call.

Safe with several API workers: every step is an idempotent DELETE ... RETURNING, so two purgers
that race on the same rows each delete a disjoint subset and record their own count.
No FastAPI here.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

import structlog
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voicelab.core.models import TERMINAL_STATUSES, Call, CallEvent, TranscriptTurn

log = structlog.get_logger("voicelab.core.retention")

PURGE_EVENT = "transcript.purged"
PURGE_BATCH_SIZE = 500
PURGE_MAX_BATCHES = 200  # at most 100 000 turns per run; the next run continues
PURGE_INTERVAL_S = 3600.0
PURGE_RUN_TIMEOUT_S = 120.0

Clock = Callable[[], datetime]
Sleep = Callable[[float], Awaitable[None]]


async def purge_transcripts(
    factory: async_sessionmaker[AsyncSession],
    retention_days: int,
    now: datetime,
    *,
    batch_size: int = PURGE_BATCH_SIZE,
    max_batches: int = PURGE_MAX_BATCHES,
) -> int:
    """Delete expired transcript turns, in batches. Returns the number of turns deleted."""
    if retention_days <= 0:
        return 0
    cutoff = now - timedelta(days=retention_days)
    terminal = [s.value for s in TERMINAL_STATUSES]
    total = 0
    for _ in range(max_batches):
        async with factory() as session, session.begin():
            ids = (
                await session.scalars(
                    select(TranscriptTurn.id)
                    .join(Call, Call.id == TranscriptTurn.call_id)
                    .where(
                        Call.status.in_(terminal),
                        Call.ended_at.is_not(None),
                        Call.ended_at < cutoff,
                    )
                    .limit(batch_size)
                )
            ).all()
            if not ids:
                break
            # Re-check the call state in the DELETE itself: a row is only deleted if its call is
            # still finished and old (idempotent, and race-free against any state change).
            deleted = (
                (
                    await session.execute(
                        delete(TranscriptTurn)
                        .where(
                            TranscriptTurn.id.in_(ids),
                            TranscriptTurn.call_id.in_(
                                select(Call.id).where(
                                    Call.status.in_(terminal),
                                    Call.ended_at.is_not(None),
                                    Call.ended_at < cutoff,
                                )
                            ),
                        )
                        .returning(TranscriptTurn.call_id)
                    )
                )
                .scalars()
                .all()
            )
            _record(session, Counter(deleted), now)
            total += len(deleted)
        if len(ids) < batch_size:
            break
    return total


def _record(session: AsyncSession, per_call: Counter[str], now: datetime) -> None:
    for call_id, count in per_call.items():
        session.add(
            CallEvent(
                call_id=call_id,
                type=PURGE_EVENT,
                payload={"turns": count, "reason": "retention"},
                at=now,
            )
        )


async def run_purge_loop(
    factory: async_sessionmaker[AsyncSession],
    retention_days: int,
    clock: Clock,
    *,
    interval_s: float = PURGE_INTERVAL_S,
    sleep: Sleep = asyncio.sleep,
    run_timeout_s: float = PURGE_RUN_TIMEOUT_S,
) -> None:
    """Purge now, then every `interval_s`, until cancelled. A failed run never stops the loop."""
    if retention_days <= 0:
        log.info("transcript_purge_disabled")
        return
    while True:
        try:
            async with asyncio.timeout(run_timeout_s):
                removed = await purge_transcripts(factory, retention_days, clock())
            if removed:
                log.info("transcript_purged", turns=removed, retention_days=retention_days)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # class name only: SQL messages can embed parameters
            log.warning("transcript_purge_failed", error=type(exc).__name__)
        await sleep(interval_s)
