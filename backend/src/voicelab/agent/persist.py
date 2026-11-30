"""Background persistence of transcript turns and call events (T-034).

The agent writes `transcript_turn` and `call_event` rows into the database shared with the API
(docs/architecture.md). Nothing here may hurt the call:

- `submit` never blocks and never raises: rows go to an in-memory queue (bounded, a full queue
  drops the row and counts it);
- one writer task drains the queue in batches, with bounded retries and backoff (the API runs the
  migrations and may start after the agent: "no such table" is retried like any transient error);
- inserts are idempotent (`ON CONFLICT (id) DO NOTHING` with ids made by the caller), so a retry
  after an ambiguous failure never duplicates a row;
- `close(timeout)` flushes what it can in the given time and reports what was dropped.

Privacy: rows hold transcript text. This module never logs it, and never logs an exception
message either (SQLAlchemy messages embed the statement parameters): class names and counters only.
The agent only inserts. It never changes the state of a call.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import DataError, IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from voicelab.core.db import create_engine, create_session_factory
from voicelab.core.models import TERMINAL_STATUSES, Call, CallEvent, TranscriptTurn

log = structlog.get_logger("voicelab.agent.persist")

QUEUE_MAX = 2000
BATCH_SIZE = 50
ATTEMPT_TIMEOUT_S = 15.0
RETRY_WINDOW_S = 60.0
BACKOFF_START_S = 0.5
BACKOFF_MAX_S = 5.0
# A call that ended longer ago than this no longer receives rows (late flushes of a call that
# just ended are normal: the API finalises the call from the webhooks before the agent flushes).
MAX_ENDED_AGE_S = 3600.0

Table = Literal["turn", "event"]
Sleep = Callable[[float], Awaitable[None]]
_TERMINAL = frozenset(s.value for s in TERMINAL_STATUSES)


@dataclass(frozen=True)
class Row:
    table: Table
    call_id: str
    values: dict[str, Any]


@dataclass
class WriterStats:
    written: int = 0
    retries: int = 0
    dropped_queue_full: int = 0
    dropped_failed: int = 0
    dropped_no_call: int = 0
    dropped_call_ended: int = 0
    dropped_shutdown: int = 0

    @property
    def dropped(self) -> int:
        return (
            self.dropped_queue_full
            + self.dropped_failed
            + self.dropped_no_call
            + self.dropped_call_ended
            + self.dropped_shutdown
        )

    def as_log(self) -> dict[str, int]:
        return {k: v for k, v in vars(self).items() if v}


def is_fatal(exc: BaseException) -> bool:
    """Not worth retrying: a constraint (e.g. the call vanished), bad data, or a bug."""
    if isinstance(exc, IntegrityError | DataError):
        return True
    return not isinstance(exc, SQLAlchemyError | OSError | TimeoutError)


class TranscriptWriter:
    def __init__(
        self,
        *,
        database_url: str | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        sleep: Sleep = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        queue_max: int = QUEUE_MAX,
        batch_size: int = BATCH_SIZE,
        retry_window_s: float = RETRY_WINDOW_S,
        attempt_timeout_s: float = ATTEMPT_TIMEOUT_S,
    ) -> None:
        if database_url is None and session_factory is None:
            raise ValueError("database_url or session_factory is required")
        self._url = database_url
        self._factory = session_factory
        self._engine: AsyncEngine | None = None
        self._sleep = sleep
        self._monotonic = monotonic
        self._wall = wall_clock
        self._queue_max = queue_max
        self._batch_size = batch_size
        self._retry_window_s = retry_window_s
        self._attempt_timeout_s = attempt_timeout_s
        self._queue: asyncio.Queue[Row | None] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._inflight = 0
        self._closed = False
        self.stats = WriterStats()

    # -- producer side (event loop, never blocks) --

    def submit(self, row: Row) -> bool:
        if self._closed:
            self.stats.dropped_shutdown += 1
            return False
        if self._queue.qsize() >= self._queue_max:
            self.stats.dropped_queue_full += 1
            return False
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="transcript-writer")
        self._queue.put_nowait(row)
        return True

    async def close(self, timeout_s: float) -> WriterStats:
        """Flush within `timeout_s`, then stop. Whatever is left is counted as dropped."""
        if self._closed:
            return self.stats
        self._closed = True
        task = self._task
        if task is not None:
            self._queue.put_nowait(None)
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout_s)
            except TimeoutError:
                task.cancel()
            except Exception as exc:  # the writer never raises; belt and braces
                log.warning("transcript.writer_failed", error_type=type(exc).__name__)
            await asyncio.gather(task, return_exceptions=True)
            left = self._inflight
            while not self._queue.empty():
                if self._queue.get_nowait() is not None:
                    left += 1
            self._inflight = 0
            self.stats.dropped_shutdown += left
        if self._engine is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._engine.dispose(), 5.0)
        return self.stats

    # -- consumer side --

    def _session_factory(self) -> async_sessionmaker[AsyncSession]:
        if self._factory is None:
            assert self._url is not None
            self._engine = create_engine(self._url)
            self._factory = create_session_factory(self._engine)
        return self._factory

    async def _run(self) -> None:
        try:
            while True:
                first = await self._queue.get()
                if first is None:
                    return
                batch = [first]
                stop = False
                while len(batch) < self._batch_size and not self._queue.empty():
                    nxt = self._queue.get_nowait()
                    if nxt is None:
                        stop = True
                        break
                    batch.append(nxt)
                self._inflight = len(batch)
                await self._write_with_retry(batch)
                self._inflight = 0
                if stop:
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # never an unretrieved task exception (its text could leak)
            log.error("transcript.writer_crashed", error_type=type(exc).__name__)

    async def _write_with_retry(self, rows: list[Row]) -> None:
        started = self._monotonic()
        delay = BACKOFF_START_S
        attempt = 0
        while True:
            attempt += 1
            try:
                async with asyncio.timeout(self._attempt_timeout_s):
                    await self._write(rows)
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                elapsed = self._monotonic() - started
                fatal = is_fatal(exc)
                if fatal or elapsed + delay > self._retry_window_s:
                    self.stats.dropped_failed += len(rows)
                    log.warning(
                        "transcript.batch_dropped",
                        rows=len(rows),
                        attempts=attempt,
                        error_type=type(exc).__name__,
                        fatal=fatal,
                    )
                    return
                self.stats.retries += 1
                if attempt == 1:
                    log.info("transcript.write_retry", error_type=type(exc).__name__)
                await self._sleep(delay)
                delay = min(delay * 2, BACKOFF_MAX_S)

    async def _write(self, rows: list[Row]) -> None:
        factory = self._session_factory()
        call_ids = sorted({r.call_id for r in rows})
        # A read-only transaction of its own: the insert transaction must start with its write
        # (SQLite cannot upgrade a stale read snapshot to a write: immediate "database locked").
        async with factory() as session:
            found = {
                cid: (status, ended_at)
                for cid, status, ended_at in (
                    await session.execute(
                        select(Call.id, Call.status, Call.ended_at).where(Call.id.in_(call_ids))
                    )
                ).all()
            }
        keep: list[Row] = []
        missing = ended = 0
        now = self._wall()
        for row in rows:
            info = found.get(row.call_id)
            if info is None:
                missing += 1
            elif (
                info[0] in _TERMINAL
                and info[1] is not None
                and now - info[1].timestamp() > MAX_ENDED_AGE_S
            ):
                ended += 1
            else:
                keep.append(row)
        if keep:
            async with factory() as session, session.begin():
                maker = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
                for table, model in (("turn", TranscriptTurn), ("event", CallEvent)):
                    values = [r.values for r in keep if r.table == table]
                    if values:
                        stmt = maker(model).on_conflict_do_nothing(index_elements=["id"])
                        await session.execute(stmt, values)
        # Counted only once the whole batch is settled (a retry re-evaluates everything).
        self.stats.written += len(keep)
        self.stats.dropped_no_call += missing
        self.stats.dropped_call_ended += ended
