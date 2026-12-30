"""S5 (#133): stage "0800-all-open" in the market cycle. Restarts, failures, the P&L gate
that reads the marker, and the wait behind long earlier tasks. Real engine and task
declarations over a MemoryStore; only I/O is replaced."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import market_cycle as mc
from backend.api.background_tasks import pnl_sync_guard as guard
from backend.api.background_tasks import session_cycle as sc
from backend.tests.market_cycle_helpers import Clock, drain, make_engine, minutes, row, tick
from backend.tests.test_market_cycle_open_characterisation_2026_12_29 import (  # noqa: F401
    KEY, MON, SAT, XMAS, Process, at, open_cycle, world)

REAL_SWEEP = sc._sweep_stale_drafts       # before any fixture patches it


def test_the_stage_declaration():
    cycle = mc.engine().cycle
    tasks = {k: t for k, t in cycle.tasks.items() if t.stage == "0800-all-open"}
    assert list(tasks)[:2] == ["prev_close_marker", "draft_sweep"]
    assert tasks["draft_sweep"].needs == ("prev_close_marker",)
    session = {"ticker_connect", "sparkline_warm_nonmcx", "sparkline_warm_mcx", "instruments",
               "chain_instruments",       # #134: every day
               "trade_fill_reconcile"}    # #131: every day
    assert {t.days for k, t in tasks.items() if k not in session} == {"nse_open"}
    assert cycle.stages["0800-all-open"].at(MON) == at(MON, 8)
    assert cycle.marker("prev_close_marker") == KEY
    assert list(cycle.stages)[:2] == ["0530-all-start", "0800-all-open"]
    cycle.finalize()


@pytest.mark.asyncio
@pytest.mark.parametrize("minute", list(minutes(at(MON, 7, 55), at(MON, 8, 5))))
async def test_a_restart_at_any_minute_runs_each_once(world, minute):
    first = Process(world)
    await first.drive(at(MON, 7))
    for now in minutes(at(MON, 7, 55), minute):
        await first.drive(now)
    second = Process(world)
    for now in minutes(minute, at(MON, 8, 6)):
        await second.drive(now)
    assert world.sweeps == 1 and world.markers[KEY] == MON.isoformat()


@pytest.mark.asyncio
async def test_a_sweep_cut_by_a_shutdown_runs_again_after_the_restart(world):
    hang = asyncio.Event()

    async def stuck():
        await hang.wait()

    with patch.object(sc, "_sweep_stale_drafts", stuck):
        eng = Process(world).engine
        eng.clock.now = at(MON, 8)
        await eng.self_heal(at(MON, 8))
        await drain(eng)
        await eng.reconcile(at(MON, 8, 1))
        await asyncio.sleep(0)
        handle = eng.handles[(MON, "draft_sweep")]
        handle.cancel()
        await asyncio.gather(handle, return_exceptions=True)
    await Process(world).drive(at(MON, 8, 2))
    assert world.sweeps == 1 and world.store.rows[(MON, "draft_sweep")].status == "done"


@pytest.mark.asyncio
async def test_a_failed_sweep_is_retried_and_recorded(world):
    server = Process(world)
    with patch.object(sc, "_sweep_stale_drafts", AsyncMock(side_effect=RuntimeError("down"))):
        await server.drive(at(MON, 8))
    assert row(server.engine, "draft_sweep", MON).status == "waiting"
    await server.drive(at(MON, 8, 31))
    assert row(server.engine, "draft_sweep", MON).status == "done" and world.sweeps == 1


@pytest.mark.asyncio
async def test_a_failed_draft_query_is_retried_not_recorded_as_done(world):
    """Through the real `_sweep_stale_drafts`: the query itself fails at 08:00."""
    calls = []

    async def cutoff(_gate):
        calls.append(1)
        return at(MON, 8)

    broken = AsyncMock()
    broken.__aenter__ = AsyncMock(side_effect=RuntimeError("db down"))
    real = REAL_SWEEP
    server = Process(world)
    with patch.object(sc, "_sweep_stale_drafts", real), \
         patch.object(sc.exchange_clock, "settlement_cutoff_for", cutoff), \
         patch("backend.api.database.async_session", return_value=broken):
        await server.drive(at(MON, 8))
        assert row(server.engine, "draft_sweep", MON).status == "waiting"
    with patch.object(sc, "_sweep_stale_drafts", AsyncMock(return_value=0)):
        await server.drive(at(MON, 8, 31))
    assert row(server.engine, "draft_sweep", MON).status == "done"


@pytest.mark.parametrize("exchange", ["MCX", "NSE"])
@pytest.mark.parametrize("hour,minute,pinned", [(7, 59, False), (8, 0, True), (8, 59, True)])
def test_held_rows_are_pinned_from_0800(exchange, hour, minute, pinned):
    """The 08:00 price reset of positions / holdings: no task, the pre-open pin does it
    (before 08:00 the closed-hours snapshot serves the row)."""
    from backend.api.helpers.snapshot_gate import is_segment_pending_open
    with patch("backend.brokers.broker_apis.fetch_holidays", return_value=set()), \
         patch("backend.brokers.broker_apis.fetch_special_sessions", return_value=[]):
        assert is_segment_pending_open(exchange, at(MON, hour, minute)) is pinned


@pytest.mark.asyncio
async def test_the_sweep_waits_for_the_marker(world):
    server = Process(world)
    with patch.object(sc, "_pcf_mark_done", AsyncMock(side_effect=RuntimeError("db"))):
        await server.drive(at(MON, 8))
    assert world.sweeps == 0 and KEY not in world.markers
    await server.drive(at(MON, 8, 31))
    assert world.sweeps == 1


@pytest.mark.asyncio
async def test_nothing_is_written_after_midnight_for_a_missed_day(world):
    await Process(world).drive(at(MON + timedelta(days=1), 0, 30))
    assert KEY not in world.markers and world.sweeps == 0


@pytest.mark.asyncio
async def test_the_pnl_sync_gate_opens_only_after_the_marker_task(world):
    assert await guard.session_roll_gate(at(MON, 8)) == "wait"
    await Process(world).drive(at(MON, 8))
    assert await guard.session_roll_gate(at(MON, 8, 1)) == "go"


@pytest.mark.asyncio
@pytest.mark.parametrize("day", [SAT, XMAS])
async def test_the_pnl_sync_gate_never_opens_on_a_closed_day(world, day):
    await Process(world).drive(at(day, 12))
    assert await guard.session_roll_gate(at(day, 12)) == "wait"
    assert world.store.rows[(day, "prev_close_marker")].status == "skipped"


@pytest.mark.asyncio
async def test_after_a_late_restart_the_marker_waits_for_a_free_slot(world):
    """The engine runs 3 tasks at once and the earlier stage goes first. SessionGuard wrote
    the marker before any task started; the cycle writes it when a slot is free."""
    release = asyncio.Event()

    async def slow(ctx):
        await release.wait()

    cycle = open_cycle()
    full = mc.engine().cycle
    for key in ("calendar_refresh", "content_news", "price_fill"):
        cycle.tasks[key] = replace(full.tasks[key], run=slow, done=None, gate=None,
                                   prod_only=False, covered=None, needs=(), after=())
    eng = make_engine(cycle, clock=Clock(), store=world.store)
    eng.clock.now = at(MON, 10)
    await eng.self_heal(at(MON, 10))
    marker = row(eng, "prev_close_marker", MON)
    assert (marker.status, marker.wait_reason) == ("waiting", "capacity")
    assert KEY not in world.markers
    release.set()
    await drain(eng)
    await tick(eng, at(MON, 10, 1), passes=3)
    assert world.markers[KEY] == MON.isoformat()
