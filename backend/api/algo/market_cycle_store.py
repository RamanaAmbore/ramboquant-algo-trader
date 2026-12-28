"""Market cycle run store: one row per (cycle_code, cycle_date, task) in `market_cycle_runs`.
A store is bound to one cycle code: it never reads or writes another cycle's rows.

The claim is one conditional write on status and attempts; every other write is
conditional on the status the caller read, so a stale pass never overwrites a running
or terminal row."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, fields
from datetime import date, datetime
from functools import wraps
from typing import Any, Optional

DB_TIMEOUT_S = 20
CLAIMABLE = ("pending", "waiting", "not_applicable", "skipped", "blocked")   # soft states re-evaluate
HARD_TERMINAL = ("done", "failed", "missed")


def _bounded(fn):
    """No store call may hang a reconcile pass."""
    @wraps(fn)
    async def call(*a, **k):
        return await asyncio.wait_for(fn(*a, **k), DB_TIMEOUT_S)
    return call


@dataclass
class Row:
    cycle_date: date
    task: str
    stage: str
    status: str = "pending"
    wait_reason: Optional[str] = None
    blocked_by: Optional[str] = None
    attempts: int = 0
    trigger_at: Optional[datetime] = None
    window_end_at: Optional[datetime] = None
    first_started_at: Optional[datetime] = None
    last_started_at: Optional[datetime] = None
    last_finished_at: Optional[datetime] = None
    last_success_at: Optional[datetime] = None
    next_attempt_at: Optional[datetime] = None
    last_duration_ms: Optional[int] = None
    last_error: Optional[str] = None
    detail: Optional[str] = None
    alerted_at: Optional[datetime] = None
    resume_at: Optional[datetime] = None  # restart grant: may start past the window
    interruptions: int = 0
    updated_at: Optional[datetime] = None
    cycle_code: str = "IN"


_COLUMNS = tuple(f.name for f in fields(Row))


def reset_values(now: datetime) -> dict:
    """Operator reset of a hard-terminal row (the only way out of done/failed/missed)."""
    return {"status": "pending", "attempts": 0, "alerted_at": None, "next_attempt_at": None,
            "wait_reason": None, "blocked_by": None, "last_error": None,
            "resume_at": None, "interruptions": 0,
            "detail": "reset by operator", "updated_at": now}


class DbStore:
    """PostgreSQL implementation over `market_cycle_runs`."""

    def __init__(self, session_factory: Any = None, *, code: str) -> None:
        self._factory, self.code = session_factory, code

    def _session(self):
        if self._factory is None:
            from backend.api.database import async_session
            self._factory = async_session
        return self._factory()

    @_bounded
    async def ensure(self, cycle_date: date, tasks: list) -> None:
        if not tasks:
            return
        from sqlalchemy.dialects.postgresql import insert
        from backend.api.models_market_cycle import MarketCycleRun as M
        stmt = insert(M).values([{"cycle_code": self.code, "cycle_date": cycle_date,
                                  "task": k, "stage": s} for k, s in tasks]).on_conflict_do_nothing()
        async with self._session() as s:
            await s.execute(stmt)
            await s.commit()

    @_bounded
    async def load(self, dates: list) -> dict:
        from sqlalchemy import select
        from backend.api.models_market_cycle import MarketCycleRun as M
        async with self._session() as s:
            found = (await s.execute(select(M).where(
                M.cycle_code == self.code, M.cycle_date.in_(dates)))).scalars().all()
        return {(r.cycle_date, r.task): Row(**{c: getattr(r, c) for c in _COLUMNS})
                for r in found}

    @_bounded
    async def _write(self, stmt, *, returning: bool = False) -> Any:
        async with self._session() as s:
            res = await s.execute(stmt.execution_options(synchronize_session=False))
            value = res.scalar_one_or_none() if returning else res.rowcount
            await s.commit()
        return value

    async def claim(self, cycle_date: date, task: str, *, max_attempts: int,
                    seen_attempts: int, trigger_at: datetime, now: datetime) -> "int | None":
        from sqlalchemy import func, update
        from backend.api.models_market_cycle import MarketCycleRun as M
        stmt = (update(M).where(
            M.cycle_code == self.code, M.cycle_date == cycle_date, M.task == task,
            M.status.in_(CLAIMABLE),
            M.attempts < max_attempts, M.attempts == seen_attempts)
            .values(status="running", attempts=M.attempts + 1, last_started_at=now,
                    first_started_at=func.coalesce(M.first_started_at, now),
                    trigger_at=trigger_at, wait_reason=None, resume_at=None, updated_at=now)
            .returning(M.attempts))
        return await self._write(stmt, returning=True)

    async def update(self, cycle_date: date, task: str, values: dict, *,
                     expect_status: Any = None) -> bool:
        from sqlalchemy import update
        from backend.api.models_market_cycle import MarketCycleRun as M
        where = [M.cycle_code == self.code, M.cycle_date == cycle_date, M.task == task]
        if expect_status is not None:
            where.append(M.status == expect_status)
        return bool(await self._write(update(M).where(*where).values(**values)))
