"""Market cycle run store: one row per (cycle_date, activity).

`MemoryStore` (tests) and `DbStore` share the semantics. The claim is a single
conditional write (single flight across passes and processes); every other write is
conditional on the status / lease owner the caller read, so a stale pass never
overwrites a running or terminal row. Leases use the store clock (the DB's).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, fields, replace
from datetime import date, datetime, timedelta
from functools import wraps
from typing import Any, Callable, Optional

LEASE_S = 120
DB_TIMEOUT_S = 20


def _bounded(fn):
    """No store call may hang a reconcile pass."""
    @wraps(fn)
    async def call(*a, **k):
        return await asyncio.wait_for(fn(*a, **k), DB_TIMEOUT_S)
    return call
CLAIMABLE = ("pending", "waiting", "not_applicable", "skipped", "blocked")   # soft states re-evaluate (B.3)
HARD_TERMINAL = ("done", "failed", "missed")
_UNSET = object()
CLEAR_LEASE = {"lease_owner": None, "lease_expires_at": None, "heartbeat_at": None, "child_pid": None}


@dataclass
class Row:
    cycle_date: date
    activity: str
    bucket: str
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
    lease_owner: Optional[str] = None
    lease_expires_at: Optional[datetime] = None
    heartbeat_at: Optional[datetime] = None
    child_pid: Optional[int] = None
    resume_at: Optional[datetime] = None  # restart grant: may start past the window
    interruptions: int = 0
    updated_at: Optional[datetime] = None


_COLUMNS = tuple(f.name for f in fields(Row))


def reset_values(now: datetime) -> dict:
    """Operator reset of a hard-terminal row (the only way out of done/failed/missed)."""
    return {"status": "pending", "attempts": 0, "alerted_at": None, "next_attempt_at": None,
            "wait_reason": None, "blocked_by": None, "last_error": None,
            "resume_at": None, "interruptions": 0,
            "detail": "reset by operator", "updated_at": now, **CLEAR_LEASE}


class MemoryStore:
    def __init__(self, clock: Callable[[], datetime]) -> None:
        self.clock = clock
        self.rows: dict = {}

    async def now(self) -> datetime:
        return self.clock()

    async def ensure(self, cycle_date: date, activities: list) -> None:
        for key, bucket in activities:
            self.rows.setdefault((cycle_date, key), Row(cycle_date, key, bucket))

    async def load(self, dates: list) -> dict:
        return {k: replace(r) for k, r in self.rows.items() if k[0] in dates}

    async def claim(self, cycle_date: date, activity: str, *, owner: str, max_attempts: int,
                    seen_attempts: int, trigger_at: datetime, now: datetime) -> "int | None":
        r = self.rows.get((cycle_date, activity))
        if (r is None or r.status not in CLAIMABLE or r.attempts >= max_attempts
                or r.attempts != seen_attempts
                or (r.lease_expires_at is not None and r.lease_expires_at >= self.clock())):
            return None
        r.status, r.attempts, r.lease_owner = "running", r.attempts + 1, owner
        r.lease_expires_at = self.clock() + timedelta(seconds=LEASE_S)
        r.heartbeat_at = r.last_started_at = r.updated_at = now
        r.first_started_at = r.first_started_at or now
        r.trigger_at, r.wait_reason, r.resume_at = trigger_at, None, None
        return r.attempts

    async def update(self, cycle_date: date, activity: str, values: dict, *,
                     expect_status: Any = None, expect_owner: Any = _UNSET) -> bool:
        r = self.rows.get((cycle_date, activity))
        if r is None or (expect_status is not None and r.status not in _as_tuple(expect_status)):
            return False
        if expect_owner is not _UNSET and r.lease_owner != expect_owner:
            return False
        for k, v in values.items():
            setattr(r, k, v)
        return True

    async def renew(self, keys: list, owner: str) -> None:
        for key in keys:
            r = self.rows.get(key)
            if r is not None and r.status == "running" and r.lease_owner == owner:
                r.heartbeat_at = self.clock()
                r.lease_expires_at = self.clock() + timedelta(seconds=LEASE_S)

    async def prune(self, before: date) -> int:
        old = [k for k in self.rows if k[0] < before]
        for k in old:
            del self.rows[k]
        return len(old)


def _as_tuple(v: Any) -> tuple:
    return (v,) if isinstance(v, str) else tuple(v)


class DbStore:
    """PostgreSQL implementation over `market_cycle_runs`."""

    def __init__(self, session_factory: Any = None) -> None:
        self._factory = session_factory

    def _session(self):
        if self._factory is None:
            from backend.api.database import async_session
            self._factory = async_session
        return self._factory()

    @_bounded
    async def now(self) -> datetime:
        from sqlalchemy import func, select
        async with self._session() as s:
            return (await s.execute(select(func.clock_timestamp()))).scalar_one()

    @_bounded
    async def ensure(self, cycle_date: date, activities: list) -> None:
        if not activities:
            return
        from sqlalchemy.dialects.postgresql import insert
        from backend.api.models_market_cycle import MarketCycleRun as M
        stmt = insert(M).values([{"cycle_date": cycle_date, "activity": k, "bucket": b}
                                 for k, b in activities]).on_conflict_do_nothing()
        async with self._session() as s:
            await s.execute(stmt)
            await s.commit()

    @_bounded
    async def load(self, dates: list) -> dict:
        from sqlalchemy import select
        from backend.api.models_market_cycle import MarketCycleRun as M
        async with self._session() as s:
            found = (await s.execute(select(M).where(M.cycle_date.in_(dates)))).scalars().all()
        return {(r.cycle_date, r.activity): Row(**{c: getattr(r, c) for c in _COLUMNS})
                for r in found}

    @_bounded
    async def _write(self, stmt, *, returning: bool = False) -> Any:
        async with self._session() as s:
            res = await s.execute(stmt.execution_options(synchronize_session=False))
            value = res.scalar_one_or_none() if returning else res.rowcount
            await s.commit()
        return value

    async def claim(self, cycle_date: date, activity: str, *, owner: str, max_attempts: int,
                    seen_attempts: int, trigger_at: datetime, now: datetime) -> "int | None":
        from sqlalchemy import func, or_, update
        from backend.api.models_market_cycle import MarketCycleRun as M
        lease = func.now() + timedelta(seconds=LEASE_S)
        stmt = (update(M).where(
            M.cycle_date == cycle_date, M.activity == activity, M.status.in_(CLAIMABLE),
            M.attempts < max_attempts, M.attempts == seen_attempts,
            or_(M.lease_expires_at.is_(None), M.lease_expires_at < func.now()))
            .values(status="running", attempts=M.attempts + 1, lease_owner=owner,
                    lease_expires_at=lease, heartbeat_at=now, last_started_at=now,
                    first_started_at=func.coalesce(M.first_started_at, now),
                    trigger_at=trigger_at, wait_reason=None, resume_at=None, updated_at=now)
            .returning(M.attempts))
        return await self._write(stmt, returning=True)

    async def update(self, cycle_date: date, activity: str, values: dict, *,
                     expect_status: Any = None, expect_owner: Any = _UNSET) -> bool:
        from sqlalchemy import update
        from backend.api.models_market_cycle import MarketCycleRun as M
        where = [M.cycle_date == cycle_date, M.activity == activity]
        if expect_status is not None:
            where.append(M.status.in_(_as_tuple(expect_status)))
        if expect_owner is not _UNSET:
            where.append(M.lease_owner.is_(None) if expect_owner is None
                         else M.lease_owner == expect_owner)
        return bool(await self._write(update(M).where(*where).values(**values)))

    async def renew(self, keys: list, owner: str) -> None:
        from sqlalchemy import func, update
        from backend.api.models_market_cycle import MarketCycleRun as M
        for cycle_date, activity in keys:
            await self._write(update(M).where(
                M.cycle_date == cycle_date, M.activity == activity, M.status == "running",
                M.lease_owner == owner).values(
                    heartbeat_at=func.now(),
                    lease_expires_at=func.now() + timedelta(seconds=LEASE_S)))

    async def prune(self, before: date) -> int:
        from sqlalchemy import delete
        from backend.api.models_market_cycle import MarketCycleRun as M
        return await self._write(delete(M).where(M.cycle_date < before))
