"""S8b (#135) after the cut-over: restarts around the new tasks, the work that used to run
inside the lifecycle dispatch, and why the probe write was kept beside the lifecycle one."""
from __future__ import annotations

import asyncio
import copy
import sqlite3
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import daily_snapshot_upsert as upsert
from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_snapshots as snaps
from backend.api.algo import market_lifecycle_handlers as mlh
from backend.api.algo import snapshot_health, snapshot_replay_guard
from backend.api.algo.market_lifecycle import market_lifecycle
from backend.api.background_tasks import post_market as pm
from backend.api.background_tasks import session_cycle as sc
from backend.tests.market_cycle_helpers import Clock, make_engine, tick
from backend.tests.test_market_cycle_snapshots_characterisation_2026_12_29 import (  # noqa: F401
    MON, TUE, WMON, WTUE, at, server, when, world)

pytestmark = pytest.mark.asyncio

BESIDE = ("nav_interim", "movers_snapshot", "snapshot_health_nse", "snapshot_health_mcx")


class Seen:
    def __init__(self, world):
        self.world, self.calls, self.dispatched, self.settled = world, [], set(), set()

    def names(self):
        return [name for _w, name in self.calls]


@pytest.fixture
def seen(world):
    s = Seen(world)

    async def nav(exchange, event_type):
        s.calls.append((world.now, "nav"))

    async def movers(exchange, event_type):
        s.calls.append((world.now, "movers"))

    async def health(exchange, event_type="close_settled"):
        s.calls.append((world.now, f"health_{exchange}"))
        return []

    async def dispatched(exchange, event_type, since):
        return (exchange, event_type) in s.dispatched

    async def settled_gates(_session):
        return set(s.settled)

    with patch.object(mlh, "_snapshot_nav", nav), patch.object(mlh, "_snapshot_movers", movers), \
         patch.object(snapshot_health, "check_close_snapshot", health), \
         patch.object(snaps, "_dispatched", dispatched), \
         patch.object(snapshot_replay_guard, "settled_gates", settled_gates):
        yield s


async def run(world, keys, start, end, *, boot_at=None):
    snaps._STATE.clear()                    # a new process
    cycle = copy.copy(mc.engine().cycle)
    cycle.tasks = {k: cycle.tasks[k] for k in keys}
    engine, now = make_engine(cycle, clock=Clock(), store=world.store), start
    while now <= end:
        world.now = now
        await tick(engine, now, boot=now == (boot_at or start), passes=2)
        now += timedelta(minutes=1)


# -- beside the lifecycle close write --------------------------------------------------
async def test_they_run_once_the_lifecycle_has_dispatched(world, seen):
    seen.dispatched = {("nse", "close"), ("nse", "close_settled"), ("mcx", "close_settled")}
    await run(world, BESIDE, at(MON, 12), at(TUE, 1))
    assert sorted(seen.calls) == sorted([
        (at(MON, 15, 30), "nav"), (at(MON, 15, 30), "movers"),
        (at(MON, 15, 45), "health_nse"), (at(MON, 23, 45), "health_mcx")])


async def test_nav_and_health_are_bounded_when_no_dispatch_is_recorded(world, seen):
    await run(world, BESIDE, at(MON, 15), at(MON, 16, 30))
    assert dict((n, w) for w, n in seen.calls) == {
        "movers": at(MON, 15, 30), "nav": at(MON, 15, 40), "health_nse": at(MON, 16, 10)}


@pytest.mark.parametrize("start,day_keys", [
    (at(MON, 16, 10), ("nav_interim", "snapshot_health_nse")),
    (at(TUE, 0, 30), ("snapshot_health_mcx",))])
async def test_a_late_start_waits_for_the_replayed_close_write(world, seen, start, day_keys):
    """The lifecycle replays a missed close after the start: nothing may run before it."""
    snaps._STATE.clear()
    cycle = copy.copy(mc.engine().cycle)
    cycle.tasks = {k: cycle.tasks[k] for k in day_keys}
    engine, now = make_engine(cycle, clock=Clock(), store=world.store), start
    while now <= start + timedelta(minutes=8):
        world.now = now
        if now == start + timedelta(minutes=5):
            assert seen.calls == []
            seen.dispatched = {("nse", "close"), ("nse", "close_settled"), ("mcx", "close_settled")}
        await tick(engine, now, boot=now == start, passes=2)
        now += timedelta(minutes=1)
    assert [w for w, _n in seen.calls] == [start + timedelta(minutes=5)] * len(day_keys)


async def test_a_late_restart_after_the_settled_rows_writes_neither(world, seen):
    seen.settled = {"NON-MCX"}
    await run(world, ("nav_interim", "movers_snapshot"), at(MON, 16), at(MON, 16, 30))
    assert seen.calls == []
    assert [world.store.rows[(MON, k)].status
            for k in ("nav_interim", "movers_snapshot")] == ["done", "done"]


async def test_a_late_restart_without_settled_rows_catches_up_the_same_day_only(world, seen):
    await run(world, ("nav_interim", "movers_snapshot"), at(MON, 23, 40), at(MON, 23, 59))
    assert sorted(seen.names()) == ["movers", "nav"]
    seen.calls.clear()
    world.store.rows.clear()
    await run(world, ("nav_interim", "movers_snapshot"), at(TUE, 0, 5), at(TUE, 1))
    assert seen.calls == []


async def test_a_restart_does_not_repeat_them(world, seen):
    await run(world, BESIDE, at(MON, 15), at(MON, 16, 15))
    assert sorted(seen.names()) == ["health_nse", "movers", "nav"]
    seen.calls.clear()
    await run(world, BESIDE, at(MON, 16, 16), at(MON, 16, 45))
    assert seen.calls == []


async def test_an_nse_holiday_has_no_nse_close_work(world, seen):
    world.nse_holidays = {MON}
    await run(world, BESIDE, at(MON, 12), at(TUE, 1))
    assert seen.names() == ["health_mcx"]


def test_the_lifecycle_keeps_only_the_book_writer():
    market_lifecycle._reset_for_test()
    mlh._reset_for_test()
    mlh.register_default_handlers()
    handlers = {h for hs in market_lifecycle._callbacks.values() for h in hs}
    assert handlers == {mlh._snapshot_close}
    market_lifecycle._reset_for_test()
    mlh._reset_for_test()


# -- restarts -----------------------------------------------------------------------------
@pytest.mark.parametrize("h,m,day", [(23, 50, WMON), (0, 5, WTUE), (0, 11, WTUE),
                                     (1, 59, WTUE), (7, 59, WTUE), (8, 0, WTUE)])
async def test_a_winter_restart_after_a_full_close_repeats_nothing(world, h, m, day):
    await server(world, at(WMON, 12), at(WTUE, 7, 58))
    before = (list(world.book), list(world.navs), list(world.sends), list(world.strategy),
              list(world.devolve))
    await server(world, at(day, h, m), at(day, h, m) + timedelta(minutes=3))
    assert (world.book, world.navs, world.sends, world.strategy, world.devolve) == before


async def test_a_first_start_with_the_old_markers_does_nothing_again(world):
    """The deploy itself: markers written by the old loops, no run rows yet."""
    world.settings = {"task_markers.close_summary_done_date": MON.isoformat(),
                      "task_markers.nav_compute_done_date": MON.isoformat(),
                      "task_markers.expiry_devolve_backfill_date": MON.isoformat()}
    world.preload = {"NON-MCX": MON, "MCX": MON}
    await server(world, at(MON, 23, 45), at(TUE, 1, 59))
    assert (world.book, world.navs, world.sends, world.devolve) == ([], [], [], [])


async def test_a_summary_cut_by_a_restart_is_not_sent_again(world):
    hang = asyncio.Event()

    async def cut(_state):
        world.sends.append(world.now)
        await hang.wait()

    cycle = copy.copy(mc.engine().cycle)
    cycle.tasks = {"close_summary": cycle.tasks["close_summary"]}
    with patch.object(pm, "_run_close_once", cut):
        engine = make_engine(cycle, clock=Clock(), store=world.store)
        world.now = at(MON, 23, 45)
        await engine.reconcile(world.now, boot=True)
        await asyncio.sleep(0)
        await engine.cancel_all()
    hang.set()
    await server(world, at(MON, 23, 47), at(TUE, 0, 30))
    assert world.sends == [at(MON, 23, 45)]
    assert world.store.rows[(MON, "close_summary")].status == "failed"


async def test_a_probe_cut_by_a_restart_runs_again_inside_its_window(world):
    cycle = copy.copy(mc.engine().cycle)
    cycle.tasks = {"nonmcx_snapshot": cycle.tasks["nonmcx_snapshot"]}
    hang = asyncio.Event()

    async def cut(_gate=None):
        await hang.wait()

    sc._snapshot_fired_today["NON-MCX"] = None
    with patch.object(sc, "_snapshot_probe_nse_mcx", cut):
        engine = make_engine(cycle, clock=Clock(), store=world.store)
        world.now = at(MON, 15, 44)
        await engine.reconcile(world.now, boot=True)
        await asyncio.sleep(0)
        await engine.cancel_all()
    hang.set()
    await server(world, at(MON, 15, 45), at(MON, 15, 50))
    assert when(world.book) == [at(MON, 15, 45)]


# -- why the probe is still a second writer ------------------------------------------------
def _book_after(writes):
    """The real upsert SQL over an in-memory `daily_book`; (ltp, captured_at) stored."""
    db = sqlite3.connect(":memory:")
    cols = ("date account segment kind symbol exchange qty lots lot_size avg_cost ltp day_pnl "
            "total_pnl prev_close prev_close_backup prev_close_source payload_json "
            "captured_at").split()
    db.execute(f"CREATE TABLE daily_book ({', '.join(cols)}, "
               "UNIQUE (date, account, kind, symbol))")
    for hhmm, ltp, settled in writes:
        row = dict.fromkeys(cols)
        row.update(date="2026-09-28", account="A", kind="positions", symbol="X", qty=1, ltp=ltp,
                   payload_json='{"settled": true}' if settled else "{}",
                   captured_at=datetime(2026, 9, 28, *hhmm, tzinfo=timezone.utc).isoformat())
        row.update(previous_close=None, previous_close_backup=None)
        db.execute(str(upsert._UPSERT_SQL), row)
    return db.execute("SELECT ltp, captured_at FROM daily_book").fetchone()


def test_without_the_probe_a_failed_settled_write_leaves_the_close_time_price():
    """`daily_book.ltp` is the next session's previous close: 15:30 close write, 15:44
    probe, 15:45 settled write failing for the account."""
    close, probe = ((10, 0), 100.0, False), ((10, 14), 101.0, False)
    assert _book_after([close, probe])[0] == 101.0
    assert _book_after([close])[0] == 100.0


def test_a_probe_after_the_settled_write_changes_no_value():
    settled, probe = ((10, 15), 102.0, True), ((10, 16), 103.0, False)
    assert _book_after([settled, probe])[0] == 102.0


# -- a time-limit cut ------------------------------------------------------------------------
@pytest.mark.parametrize("key,latch,body", [
    ("nav_final", "nav_done", "_run_nav_compute_once"),
    ("strategy_snapshot", "strategy_done", "_run_strategy_snapshot_once")])
async def test_a_cut_run_is_not_recorded_as_done(key, latch, body):
    """Both bodies latch before their work; a cut must not leave the latch behind."""
    day = date(2026, 9, 28)

    async def hangs(state):
        state[latch] = day
        await asyncio.Event().wait()

    snaps._STATE.clear()
    done = mc.engine().cycle.tasks[key].done
    with patch.object(pm, body, hangs), pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(mc.engine().cycle.tasks[key].run(None), 0.05)
    assert latch not in snaps._STATE and await done(day) is False


async def test_a_retry_joins_a_close_summary_still_running():
    started, release = [], asyncio.Event()

    async def slow():
        started.append(1)
        await release.wait()

    snaps._IN_FLIGHT.clear()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(snaps._shielded("close_summary", slow), 0.05)
    second = asyncio.create_task(snaps._shielded("close_summary", slow))
    await asyncio.sleep(0)
    release.set()
    await second
    assert started == [1]


async def test_an_idle_engine_holds_nav_summary_and_strategy_only(world):
    with patch("backend.shared.helpers.utils.is_engine_idle", lambda: True):
        await server(world, at(MON, 12), at(TUE, 1))
    assert (world.navs, world.sends, world.strategy) == ([], [], [])
    assert when(world.book) == [at(MON, 15, 44), at(MON, 23, 44)] and world.devolve


# -- the event lookup itself ----------------------------------------------------------------
async def test_the_dispatch_lookup_reads_the_lifecycle_event_table():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from backend.api.models import MarketLifecycleEvent as E

    db = create_engine("sqlite://")
    E.__table__.create(db)
    fired = datetime(2026, 9, 28, 15, 30)
    with Session(db) as s:
        s.add(E(id=1, exchange="nse", event_type="close", fired_at=fired,
                handlers_run=1, handlers_failed=0))
        s.commit()

    class _Async:
        async def __aenter__(self):
            self.s = Session(db)
            return self

        async def __aexit__(self, *_):
            self.s.close()

        async def execute(self, stmt):
            return self.s.execute(stmt)

    early = fired - timedelta(minutes=1)
    with patch("backend.api.database.async_session", _Async):
        assert await snaps._dispatched("nse", "close", early) is True
        assert await snaps._dispatched("nse", "close_settled", early) is False
        assert await snaps._dispatched("mcx", "close", early) is False
        assert await snaps._dispatched("nse", "close", fired + timedelta(minutes=1)) is False

