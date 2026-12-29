"""Shared fixtures of the market-cycle tests: injected clock, MemoryStore, synthetic
registry, and a drain of the tasks one reconcile pass started."""
import asyncio
import copy
import dataclasses
import logging
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import date, datetime, time as dtime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar
from backend.api.algo.market_cycle_store import CLAIMABLE, Row
from backend.api.algo import market_cycle_types as types
from backend.api.algo.market_cycle_stages import DAY_STARTS_AT, EXCHANGES_OF
from backend.api.algo.market_cycle_types import EVERY_DAY, IN_WINDOW, Cycle

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 28)          # a Monday


def when(h, m=0, day=DAY):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=IST)


def at(fn, tz=IST):
    """IN's trigger builders for the synthetic cycles."""
    return types.at(fn, tz)


def end_of_day(days=0, tz=IST):
    return types.end_of_day(days, tz)


class Clock:
    def __init__(self, now=None):
        self.now = now or when(6)

    def __call__(self):
        return self.now


class MemoryStore:
    """In-process stand-in for `DbStore` with the same conditional semantics."""

    def __init__(self, clock=None):
        self.rows: dict = {}

    async def ensure(self, cycle_date, tasks):
        for key, stage in tasks:
            self.rows.setdefault((cycle_date, key), Row(cycle_date, key, stage))

    async def load(self, dates):
        return {k: replace(r) for k, r in self.rows.items() if k[0] in dates}

    async def claim(self, cycle_date, task, *, max_attempts, seen_attempts, trigger_at, now):
        r = self.rows.get((cycle_date, task))
        if (r is None or r.status not in CLAIMABLE or r.attempts >= max_attempts
                or r.attempts != seen_attempts):
            return None
        r.status, r.attempts = "running", r.attempts + 1
        r.last_started_at = r.updated_at = now
        r.first_started_at = r.first_started_at or now
        r.trigger_at, r.wait_reason, r.resume_at = trigger_at, None, None
        return r.attempts

    async def update(self, cycle_date, task, values, *, expect_status=None):
        r = self.rows.get((cycle_date, task))
        if r is None or (expect_status is not None and r.status != expect_status):
            return False
        for k, v in values.items():
            setattr(r, k, v)
        return True


def catchup(base=IN_WINDOW, attempts=1, **changes):
    """A declared catchup with test numbers: by default one attempt, in its window only."""
    return dataclasses.replace(base, max_attempts=attempts, **changes)


def declare_task(c, key, *, stage="b1", days=EVERY_DAY, of=None, uses=(), **kw):
    return c.stages[stage].task(key, days=days, catchup=of or catchup(), uses=uses, **kw)


def in_cycle(name="t", **changes):
    """A synthetic cycle with IN's zone, calendar and day rules."""
    return Cycle(name, **{"code": "IN", "tz": IST, "calendar": market_cycle_calendar,
                          "day_starts_at": DAY_STARTS_AT, "day_rules": EXCHANGES_OF, **changes})


def cycle_with(window=lambda: dtime(8, 0)):
    c = in_cycle()
    c.stage("b1", at=at(lambda: dtime(5, 30)), until=at(window))
    return c


def make_engine(cycle, clock=None, store=None):
    clock = clock or Clock()
    eng = mc.Engine(cycle, store or MemoryStore(clock), spacing_s=0)
    eng.clock = clock
    return eng


async def drain(eng):
    while eng._live():
        await asyncio.gather(*[eng.handles[k] for k in eng._live()], return_exceptions=True)


async def tick(eng, now, *, passes=1, boot=False):
    """Reconcile at `now` and wait for what it started."""
    eng.clock.now = now
    started = await (eng.self_heal(now) if boot else eng.reconcile(now))
    await drain(eng)
    for _ in range(passes - 1):
        started += await eng.reconcile(now)
        await drain(eng)
    return started


def row(eng, key, day=DAY):
    return eng.store.rows[(day, key)]


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def __enter__(self):
        self._log = logging.getLogger("backend.api.algo.market_cycle")
        from backend.api.algo.market_cycle_log import logger
        self._log = getattr(logger, "logger", logger)
        self._level = self._log.level
        self._log.setLevel(logging.INFO)
        self._log.addHandler(self)
        return self

    def __exit__(self, *a):
        self._log.removeHandler(self)
        self._log.setLevel(self._level)

    def at(self, level):
        return [r.getMessage() for r in self.records if r.levelno == level]


def minutes(start, end, step=1):
    t = start
    while t <= end:
        yield t
        t += timedelta(minutes=step)


def sync_patchers() -> list:
    """For harnesses that run the real registry as prod: the P&L chain must never launch
    the real sync scripts."""
    ps = "backend.api.background_tasks.pnl_sync."
    return [patch(ps + "_run_pnl_sync_step", AsyncMock(return_value=True)),
            patch(ps + "_check_tradebook_month_coverage_gap", AsyncMock()),
            patch(ps + "_check_pnl_sync_staleness", AsyncMock()),
            # session tasks (#134): no real ticker connect, warm or instrument download
            patch("backend.api.background_tasks.session_cycle._snapshot_restart_ticker", MagicMock()),
            patch("backend.api.background_tasks.warm_tasks._sparkline_warm_once", AsyncMock()),
            patch("backend.api.background_tasks.data_refresh._warm_instruments", AsyncMock(return_value=True)),
            patch("backend.api.background_tasks.data_refresh._warm_chain_instruments", AsyncMock(return_value=True)),
            patch("backend.api.algo.entry_baseline_reconcile.run_entry_baseline_reconciliation",
                  AsyncMock()),
            # close jobs (#139): no real ticker, log parse or broker rollup
            patch("backend.api.background_tasks.session_cycle._snapshot_stop_ticker", MagicMock()),
            patch("backend.api.background_tasks.session_cycle._snapshot_unsub_nonmcx", AsyncMock()),
            patch("backend.api.background_tasks.ops_tasks._visitor_log_once", AsyncMock()),
            patch("backend.api.background_tasks.ops_tasks._broker_issue_daily_once", AsyncMock())]


@contextmanager
def no_real_sync():
    with ExitStack() as stack:
        for p in sync_patchers():
            stack.enter_context(p)
        yield


def ticker_engine():
    """A server running only the cycle's `ticker_connect` task."""
    cycle = copy.copy(mc.engine().cycle)
    cycle.tasks = {"ticker_connect": cycle.tasks["ticker_connect"]}
    return make_engine(cycle, clock=Clock(), store=MemoryStore())


async def ticker_pass(now, engine=None):
    """One pass of `ticker_connect` at `now` (a fresh server unless `engine` is given)."""
    with patch.object(market_cycle_calendar, "refresh_schedule", AsyncMock()):
        await tick(engine or ticker_engine(), now)
