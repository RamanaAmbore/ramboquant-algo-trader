"""
Generic bounded async event queue for high-frequency append-only writers.

Replaces the per-row `async_session()` pattern used by AgentEvent,
AlgoOrderEvent and McpAudit with a coalescing batch INSERT that fires
every `flush_interval_s` seconds.

Usage
-----
  queue = EventQueue(
      MyModel,
      name="my_table",
      max_queue=10_000,
      on_full="drop",       # or "sync"
  )
  await queue.start()

  await queue.enqueue(col_a=1, col_b="x")   # O(1), non-blocking normally

  await queue.stop()   # flush remaining rows, cancel task

Health
------
  queue.get_health() -> dict with depth, dropped, last_flush_epoch,
                         last_batch_size, worker_alive.

on_full policy
--------------
  "drop" (default) — silently drop + increment counter. Suits high-cadence
      writers where a brief DB stall is tolerable. Agent events use this.
  "keep" — the row is queued past max_queue (memory grows while the database
      is down), with a rate-limited WARNING, up to hard_limit (10 x max_queue);
      only beyond that is a row dropped, with an ERROR. Order events use this.
  "sync" — fall back to a direct session.add() insert for the ONE overflowing
      row, with a WARNING log. Suits compliance / forensic writers (MCP audit)
      where every row must land.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any, Literal, Type

from sqlalchemy import insert
from sqlalchemy.exc import (
    CompileError, DataError, DBAPIError, IntegrityError, StatementError,
)

from backend.api.database import async_session
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# SQLSTATE classes that name the row itself: data, constraint, size limit.
_BAD_ROW_SQLSTATES = ("22", "23", "54")


def _is_bad_row(exc: BaseException) -> bool:
    """True when retrying the same row can never succeed. Connection errors
    and everything unrecognised stay retryable."""
    if isinstance(exc, (IntegrityError, DataError, CompileError)):
        return True
    if not isinstance(exc, DBAPIError):
        return isinstance(exc, StatementError)     # failed before the driver
    if exc.connection_invalidated:
        return False
    # asyncpg reports most data errors as a plain DBAPIError (e.g. 22001), and
    # a value it cannot encode as an InterfaceError caused by a ValueError.
    if str(getattr(exc.orig, "sqlstate", None) or "")[:2] in _BAD_ROW_SQLSTATES:
        return True
    return isinstance(getattr(exc.orig, "__cause__", None), ValueError)


class EventQueue:
    """Bounded async queue with a background flush task.

    Parameters
    ----------
    table_model:
        SQLAlchemy ORM model class. Used for both the bulk `insert()`
        statement and the fallback `session.add()` on queue-full.
    name:
        Short label used in log messages and health keys.
    batch_size:
        Maximum rows per INSERT statement.
    flush_interval_s:
        Seconds between flush attempts when the queue is non-empty.
    max_queue:
        Maximum deque length. Additional items trigger `on_full` policy.
    on_full:
        "drop" — increment counter, log WARNING, discard item.
        "sync" — immediately insert the item in its own session (blocks
                  the caller's coroutine for one DB round-trip).
        "keep" — queue it anyway; a row is never dropped for lack of room.
    """

    def __init__(
        self,
        table_model: Type[Any],
        *,
        name: str = "",
        batch_size: int = 500,
        flush_interval_s: float = 1.0,
        max_queue: int = 10_000,
        on_full: Literal["drop", "sync", "keep"] = "drop",
        session_factory=None,
        hard_limit: int | None = None,
    ) -> None:
        self.table_model    = table_model
        self.name           = name or table_model.__tablename__
        self.batch_size     = batch_size
        self.flush_interval = flush_interval_s
        self.max_queue      = max_queue
        self.on_full        = on_full
        self.hard_limit     = hard_limit or max_queue * 10
        self._session_factory = session_factory or async_session

        self._queue: deque[dict] = deque()
        self._task:  asyncio.Task | None = None
        self._stopping: asyncio.Event | None = None
        self._overflowed: int = 0

        # Health counters (written only by _flush / enqueue, read by get_health)
        self._dropped:        int   = 0
        self._last_flush:     float = 0.0
        self._last_batch:     int   = 0

    # ── Producer API ─────────────────────────────────────────────────────────

    async def enqueue(self, **kwargs: Any) -> None:
        """Add one row's keyword args to the queue.

        Non-blocking in the common case.  On queue-full: drops with a
        warning (on_full="drop") or performs a sync insert (on_full="sync").
        """
        if len(self._queue) >= self.max_queue:
            if self.on_full == "keep":
                self._keep(kwargs)
                return
            self._dropped += 1
            logger.warning(
                f"event_queue[{self.name}]: queue full "
                f"(dropped={self._dropped}, max={self.max_queue})"
            )
            if self.on_full == "sync":
                await self._sync_insert(kwargs)
            return
        self._queue.append(kwargs)

    def enqueue_nowait(self, **kwargs: Any) -> None:
        """Synchronous fast-path for drop-mode callers in non-async contexts.

        Safe to call from a sync function (e.g. a KiteTicker callback or a
        Litestar sync route handler) without requiring a running event loop.
        On queue-full: increments dropped counter and discards — ``on_full``
        "sync" is intentionally NOT honoured here because a sync DB round-trip
        from a non-async context would block the event loop thread.

        Only use this method when the caller is a ``def`` (not ``async def``)
        and cannot ``await``.  Prefer ``enqueue()`` everywhere else.
        """
        if len(self._queue) >= self.max_queue:
            if self.on_full == "keep":
                self._keep(kwargs)
                return
            self._dropped += 1
            logger.warning(
                f"event_queue[{self.name}]: queue full "
                f"(dropped={self._dropped}, max={self.max_queue})"
            )
            return
        self._queue.append(kwargs)

    def _keep(self, kwargs: dict) -> None:
        """Queue a row past max_queue, up to hard_limit; log the first and
        every 1000th."""
        if len(self._queue) >= self.hard_limit:
            self._dropped += 1
            if self._dropped % 1000 == 1:
                logger.error(
                    f"event_queue[{self.name}]: hard limit {self.hard_limit} reached, "
                    f"rows are being DROPPED (dropped={self._dropped})"
                )
            return
        self._queue.append(kwargs)
        self._overflowed += 1
        if self._overflowed % 1000 == 1:
            logger.warning(
                f"event_queue[{self.name}]: over max={self.max_queue}, rows kept "
                f"(depth={len(self._queue)}); is the database reachable?"
            )

    async def flush(self) -> None:
        """Write one batch now, for a row that must be on record before acting."""
        await self._flush()

    # ── Lifespan API ─────────────────────────────────────────────────────────

    async def start(self) -> None:
        """Start the background flush task. Safe to call multiple times."""
        if self._task is None or self._task.done():
            self._stopping = asyncio.Event()
            self._task = asyncio.create_task(
                self._flush_loop(), name=f"event-queue-{self.name}"
            )
            logger.info(f"event_queue[{self.name}]: flush task started")

    async def stop(self) -> None:
        """Flush ALL remaining items (multiple batches if needed), then cancel task."""
        # Signal rather than cancel: a cancel during a flush would lose the
        # batch already popped. Only a flush stuck past 5 s is cancelled.
        if self._task is not None and not self._task.done():
            self._stopping.set()
            try:
                await asyncio.wait_for(self._task, 5.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
        # Drain all remaining items — bounded to 3 consecutive failures to avoid
        # hanging on DB down, but does not penalise successful partial flushes.
        _drain_failures = 0
        while self._queue and _drain_failures < 3:
            prev_size = len(self._queue)
            await self._flush()
            if len(self._queue) >= prev_size:
                _drain_failures += 1
            else:
                _drain_failures = 0
        if self._queue:
            logger.warning(
                f"event_queue[{self.name}]: gave up draining after 3 consecutive failures "
                f"({len(self._queue)} items lost)"
            )
        logger.info(f"event_queue[{self.name}]: stopped, flushed remaining")

    # ── Health surface ────────────────────────────────────────────────────────

    def get_health(self) -> dict[str, Any]:
        return {
            "depth":            len(self._queue),
            "dropped":          self._dropped,
            "last_flush_epoch": round(self._last_flush, 3) if self._last_flush else None,
            "last_batch_size":  self._last_batch,
            "worker_alive":     self._task is not None and not self._task.done(),
        }

    # ── Internal ─────────────────────────────────────────────────────────────

    async def _flush_loop(self) -> None:
        while not self._stopping.is_set():
            try:
                try:
                    await asyncio.wait_for(self._stopping.wait(), self.flush_interval)
                except asyncio.TimeoutError:
                    await self._flush()
            except asyncio.CancelledError:
                return
            except Exception as exc:
                logger.error(f"event_queue[{self.name}]: flush loop error: {exc}")

    async def _flush(self) -> None:
        """Drain up to batch_size rows in one bulk INSERT + commit."""
        if not self._queue:
            return

        batch: list[dict] = []
        while self._queue and len(batch) < self.batch_size:
            batch.append(self._queue.popleft())

        if not batch:
            return

        try:
            async with self._session_factory() as session:
                await session.execute(insert(self.table_model), batch)
                await session.commit()
            self._last_flush = time.time()
            self._last_batch = len(batch)
        except asyncio.CancelledError:
            self._queue.extendleft(reversed(batch))
            raise
        except Exception as exc:
            if not _is_bad_row(exc):
                self._requeue_failed(batch, exc)
                return
            # Bad data in ONE specific row (e.g. an FK pointing at a row
            # already deleted elsewhere, or a value too long/wrong-typed
            # for its column) — genuinely safe to isolate and drop that
            # row only. Every other exception below (connection-level,
            # transient) preserves the original whole-batch re-queue.
            logger.warning(
                f"event_queue[{self.name}]: bulk flush hit a bad-row error "
                f"({len(batch)} rows): {exc} — falling back to per-row insert"
            )
            await self._flush_rows_individually(batch)

    def _requeue_failed(self, batch: list[dict], exc: Exception) -> None:
        """Put a batch that failed for a transient reason back at the front so
        the next cycle retries it. This is the ONLY path for connection-level
        failures (OperationalError, InterfaceError, etc.): McpAudit's
        on_full="sync" land-every-row guarantee depends on a transient outage
        being retried, not dropped, so it must never be weakened."""
        logger.warning(
            f"event_queue[{self.name}]: bulk flush failed ({len(batch)} rows): {exc}"
        )
        self._queue.extendleft(reversed(batch))

    async def _flush_rows_individually(self, batch: list[dict]) -> None:
        """Per-row fallback after a bulk flush raised a bad-row error.

        Inserts rows one at a time, each in its own fresh session. A row
        that raises the SAME bad-data error class is logged and dropped —
        it's the one actually at fault. Any OTHER exception encountered
        mid-loop (e.g. a connection drop between rows) is NOT a bad-data
        error — that row and every remaining not-yet-attempted row are
        re-queued at the front (preserving the whole-batch retry guarantee
        for transient failures) and the loop stops immediately. Rows
        already committed earlier in the loop are never re-queued, so a
        retry can never re-insert a duplicate.
        """
        for i, row in enumerate(batch):
            try:
                async with self._session_factory() as session:
                    await session.execute(insert(self.table_model), [row])
                    await session.commit()
            except asyncio.CancelledError:
                self._queue.extendleft(reversed(batch[i:]))
                raise
            except Exception as other_exc:
                if _is_bad_row(other_exc):
                    self._dropped += 1
                    log = logger.error if self.on_full == "keep" else logger.warning
                    log(f"event_queue[{self.name}]: dropping bad row "
                        f"({other_exc.__class__.__name__}): {other_exc}")
                    continue
                remaining = batch[i:]
                logger.warning(
                    f"event_queue[{self.name}]: per-row fallback hit a "
                    f"non-bad-data error ({other_exc.__class__.__name__}) — "
                    f"re-queuing this row and {len(remaining) - 1} remaining "
                    f"unattempted row(s) for retry: {other_exc}"
                )
                self._queue.extendleft(reversed(remaining))
                return

    async def _sync_insert(self, kwargs: dict) -> None:
        """Insert one row directly (queue-full sync fallback)."""
        try:
            async with self._session_factory() as session:
                session.add(self.table_model(**kwargs))
                await session.commit()
        except Exception as exc:
            logger.warning(
                f"event_queue[{self.name}]: sync-insert fallback failed: {exc}"
            )
