"""Shared fixtures of the market-cycle tests: injected clock, MemoryStore, synthetic
registry, and a drain of the tasks one reconcile pass started."""
import asyncio
import logging
from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

from backend.api.algo import market_cycle as mc
from backend.api.algo.market_cycle_store import MemoryStore
from backend.api.algo.market_cycle_types import Cycle, at

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 28)          # a Monday


def when(h, m=0, day=DAY):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=IST)


class Clock:
    def __init__(self, now=None):
        self.now = now or when(6)

    def __call__(self):
        return self.now


def cycle_with(window=lambda: dtime(8, 0)):
    c = Cycle("t")
    c.bucket("b1", trigger=at(lambda: dtime(5, 30)), window=at(window))
    return c


def make_engine(cycle, clock=None, store=None, since=DAY):
    clock = clock or Clock()
    eng = mc.Engine(cycle, store or MemoryStore(clock), spacing_s=0)
    eng.clock = clock
    eng.modes = {b: ("on", since) for b in cycle.buckets}
    return eng


async def drain(eng):
    while eng._live():
        await asyncio.gather(*[eng.tasks[k] for k in eng._live()], return_exceptions=True)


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
