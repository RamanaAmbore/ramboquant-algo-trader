"""Restart property (framework G.1): a full cycle with a kill and restart at every
minute from 00:00 on D to 05:30 on D+2, on a synthetic and on the real registry with
stub bodies. Plus a kill in the middle of every started body."""
import copy
import logging
from collections import Counter
from dataclasses import replace
from datetime import datetime, time as dtime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_day_start as ds  # noqa: F401
from backend.api.algo import market_cycle_eval as ev
from backend.api.algo import market_cycle_exec as ex
from backend.api.algo.market_cycle_store import MemoryStore
from backend.api.algo.market_cycle_types import Cycle, Retry, at, next_day
from backend.tests.market_cycle_helpers import DAY, Capture, Clock, make_engine, minutes, tick, when

pytestmark = pytest.mark.asyncio

START, END = when(0), when(5, 30, DAY + timedelta(days=2))


class World:
    """The business markers the bodies write (they survive a restart)."""

    def __init__(self):
        self.marks, self.calls = set(), Counter()

    def body(self, key, fail_first=False, always_fail=False):
        async def run(ctx):
            k = (ctx.cycle_date, key)
            self.calls[k] += 1
            if always_fail or (fail_first and ctx.attempt == 1):
                raise RuntimeError("boom")
            self.marks.add(k)

        async def done(d):
            return (d, key) in self.marks
        return run, done


def synthetic(world):
    c = Cycle("p")
    c.bucket("am", trigger=at(lambda: dtime(5, 30)), window=at(lambda: dtime(8, 0)))
    c.bucket("night", trigger=at(lambda: dtime(23, 55)), window=next_day(at(lambda: dtime(8, 0))))
    c.bucket("maint", trigger=next_day(at(lambda: dtime(2, 0))), window=next_day(at(lambda: dtime(5, 30))))

    async def gate(ctx):
        return ctx.now.time() >= dtime(7, 0)

    specs = [("am", "a", dict(fail_first=True), dict(retry=Retry(1800, 3))),
             ("am", "b", {}, dict(needs=["a"])),
             ("am", "f", dict(always_fail=True), dict(retry=Retry(600, 2))),
             ("am", "g", {}, dict(needs=["f"])),
             ("am", "h", {}, dict(after=["f", "g"], gate=gate)),
             ("am", "send", {}, dict(on_interrupt="fail", retry=Retry(300, 3))),
             ("night", "n", {}, dict(late_ok=True)),
             ("maint", "m", {}, dict(after=["n"]))]
    for bucket, key, body_kw, kw in specs:
        run, done = world.body(key, **body_kw)
        c.buckets[bucket].activity(key, done=done, **kw)(run)
    c.finalize()
    return c


def real(world):
    src = mc.engine().cycle
    c = Cycle("r")
    b = src.buckets["day_start"]
    c.bucket(b.key, trigger=b.trigger, window=b.window)

    async def gate(ctx):
        return ctx.now.time() >= dtime(8, 0)

    for key, a in src.activities.items():
        run, done = world.body(key, fail_first=key in ("content_market", "calendar_refresh"))
        c.activities[key] = replace(a, run=run, done=done, gate=gate if key == "content_digest" else None)
    c.finalize()
    return c


@pytest.fixture(autouse=True)
def _env():
    with patch.object(ev, "_is_prod", return_value=True), \
         patch.object(ev, "_engine_idle", return_value=False), \
         patch.object(cal, "refresh_schedule", AsyncMock()), \
         patch.object(mc.mlog, "log_transition"), patch.object(ex, "log_transition"):
        yield


def signature(eng):
    return {k: (r.status, r.attempts) for k, r in eng.store.rows.items()}


def clone(eng, world, factory):
    """A new process over a copy of the table and the markers."""
    w = World()
    w.marks, w.calls = set(world.marks), Counter(world.calls)
    clock = Clock(eng.clock.now)
    store = MemoryStore(clock)
    store.rows = {k: copy.copy(r) for k, r in eng.store.rows.items()}
    return make_engine(factory(w), clock=clock, store=store), w


def check(eng, world, log):
    for (d, key), n in world.calls.items():
        assert n <= eng.cycle.activities[key].retry.max_attempts, (d, key, n)
    alerts = Counter((r.cycle_date, r.activity) for r in log.records if r.levelno == logging.CRITICAL)
    assert all(n == 1 for n in alerts.values()), alerts


@pytest.mark.parametrize("factory", [synthetic, real])
async def test_kill_and_restart_at_every_minute(factory):
    world = World()
    base = make_engine(factory(world))
    times = list(minutes(START, END))
    checkpoints, sigs = [], []
    with Capture() as log:
        for t in times:
            checkpoints.append(clone(base, world, factory))
            await tick(base, t)
            sigs.append(signature(base))
    check(base, world, log)
    statuses = {s for s, _ in sigs[-1].values()}
    assert "done" in statuses and sum(world.calls.values()) > 0
    for i, (eng, w) in enumerate(checkpoints):
        with Capture() as log:
            for j in range(i, len(times)):
                await tick(eng, times[j], boot=(j == i))
                if signature(eng) == sigs[j]:
                    break
            else:
                pytest.fail(f"restart at {times[i]} never converged")
        check(eng, w, log)


@pytest.mark.parametrize("factory", [synthetic, real])
async def test_kill_in_the_middle_of_every_body(factory):
    world = World()
    base = make_engine(factory(world))
    points = []
    for t in minutes(START, END):
        before = clone(base, world, factory)
        calls = Counter(world.calls)
        await tick(base, t)
        points += [(t, key, before) for key in (world.calls - calls)]
    assert points
    for t, (d, key), (snapshot, w0) in points:
        eng, w = clone(snapshot, w0, factory)
        real_execute = ex.execute

        async def dies(cycle, store, act, r, ctx):
            if (ctx.cycle_date, act.key) != (d, key):
                await real_execute(cycle, store, act, r, ctx)

        with Capture() as log:
            with patch.object(ex, "execute", dies):
                await tick(eng, t)
            assert eng.store.rows[(d, key)].status == "running"
            terminal_at = None
            for later in minutes(t + timedelta(minutes=3), t + timedelta(hours=3)):
                fresh = make_engine(eng.cycle, clock=eng.clock, store=eng.store)
                await tick(fresh, later, boot=True)
                r = eng.store.rows[(d, key)]
                if r.status in ("done", "failed", "missed") and terminal_at is None:
                    terminal_at = w.calls[(d, key)]
        assert terminal_at is None or w.calls[(d, key)] == terminal_at
        assert eng.store.rows[(d, key)].status != "running"
        assert eng.store.rows[(d, key)].attempts <= eng.cycle.activities[key].retry.max_attempts
        if eng.cycle.activities[key].on_interrupt == "fail":
            assert eng.store.rows[(d, key)].status == "failed" and w.calls[(d, key)] == 0
        check(eng, w, log)
