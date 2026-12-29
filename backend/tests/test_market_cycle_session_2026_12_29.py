"""S7 (#134): the session-open tasks in the market cycle. Declaration, restart of a
process-local connection, slots, failures, the dump guards and time limits."""
from __future__ import annotations

import asyncio
import inspect
from contextlib import ExitStack
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_session as mses
from backend.api.algo.market_cycle_store import DbStore, Row
from backend.api.algo.market_cycle_types import CONNECT, EVERY_DAY, NotApplicableNow
from backend.api.background_tasks import data_refresh as dr
from backend.api.background_tasks import session_cycle as sc
from backend.tests.market_cycle_helpers import (
    Clock, MemoryStore, catchup, cycle_with, declare_task, drain, make_engine, row, tick, when)
from backend.tests.test_market_cycle_session_characterisation_2026_12_29 import (  # noqa: F401
    MON, TUE, TickerServer, at, process, ticker)
from backend.tests.test_market_cycle_country_2026_12_28 import db, pg_url  # noqa: F401

pytestmark = pytest.mark.asyncio

KEYS = ("ticker_connect", "sparkline_warm_nonmcx", "sparkline_warm_mcx",
        "sparkline_warm_night", "instruments", "chain_instruments")


def test_the_declaration():
    cycle = mc.engine().cycle
    tasks = {k: cycle.tasks[k] for k in KEYS}
    assert all(t.slotless and t.days == EVERY_DAY and not t.prod_only for t in tasks.values())
    assert [k for k, t in tasks.items() if t.per_process] == ["ticker_connect"]
    assert tasks["ticker_connect"].catchup is CONNECT and tasks["ticker_connect"].limit_s
    assert {tasks[k].stage for k in KEYS} == {"0800-all-open", "0200-all-maint"}
    # a cut download keeps its thread, so no limit and no retry
    for k in ("instruments", "chain_instruments"):
        assert tasks[k].limit_s is None and tasks[k].catchup.max_attempts == 1
    assert tasks["instruments"].at is not None and not tasks["chain_instruments"].after
    cycle.finalize()


def test_the_old_schedulers_are_gone():
    from backend.api import background as bg
    for name in ("_task_expiry_check", "_task_sparkline_warm", "_ds_tick_ticker_restart",
                 "_sg_recover_ticker_connect"):
        assert not hasattr(bg, name), name
    for fn in (dr._task_instruments, dr._task_chain_instruments):
        assert "while True" not in inspect.getsource(fn)
    from backend.shared.helpers.settings import SEEDS
    assert "algo.expiry_check_time" not in {s[1] for s in SEEDS}


# -- ticker across restarts (one run table) ----------------------------------------
async def test_a_done_connect_is_made_again_by_the_next_process_only(ticker):
    first = TickerServer(ticker)
    await first.run(at(MON, 8), at(MON, 8, 3))
    assert row(first.engine, "ticker_connect", MON).status == "done"
    second = TickerServer(ticker)
    await second.run(at(MON, 9), at(MON, 9, 3))
    assert ticker.connects == [at(MON, 8), at(MON, 9)]
    assert row(second.engine, "ticker_connect", MON).status == "done"


async def test_yesterdays_connect_is_never_reopened(ticker):
    await TickerServer(ticker).run(at(MON, 8), at(MON, 8, 1))
    server = TickerServer(ticker)
    await server.run(at(TUE, 2), at(TUE, 2, 3))
    assert ticker.connects == [at(MON, 8)]
    assert row(server.engine, "ticker_connect", MON).status == "done"


async def test_a_restart_after_the_window_leaves_the_row_done(ticker):
    await TickerServer(ticker).run(at(MON, 8), at(MON, 8, 1))
    server = TickerServer(ticker)
    await server.run(at(MON, 23, 40), at(MON, 23, 45))
    assert ticker.connects == [at(MON, 8)]
    assert row(server.engine, "ticker_connect", MON).status == "done"


async def test_a_startup_connect_counts_as_the_days_connect_after_a_restart(ticker):
    await TickerServer(ticker).run(at(MON, 8), at(MON, 8, 1))
    server = TickerServer(ticker)
    ticker.startup_connect(at(MON, 9))
    await server.run(at(MON, 9), at(MON, 9, 3))
    assert ticker.connects == [at(MON, 8)]


async def test_a_closed_day_is_asked_every_five_minutes_without_using_attempts(ticker):
    ticker.verdict = sc._CAL_CLOSED
    asked = []
    real = ticker.verdict_of

    async def counting(day):
        asked.append(ticker.clock.now)
        return await real(day)

    with patch.object(sc, "_ticker_calendar_verdict", counting):
        server = TickerServer(ticker)
        await server.run(at(MON, 8), at(MON, 8, 30))
    r = row(server.engine, "ticker_connect", MON)
    assert (r.status, r.attempts) == ("not_applicable", 0)
    # 300 s after the previous attempt ENDED, so one-minute passes see it at the sixth
    assert [t.minute for t in asked] == [0, 6, 12, 18, 24, 30]


# -- slots ---------------------------------------------------------------------
async def test_a_slotless_task_neither_waits_for_nor_holds_a_slot():
    gate = asyncio.Event()
    cycle = cycle_with()
    for n in range(mc.MAX_CONCURRENT):
        declare_task(cycle, f"slow{n}")(lambda ctx: gate.wait())
    declare_task(cycle, "quick", slotless=True)(lambda ctx: gate.wait())
    declare_task(cycle, "late")(lambda ctx: gate.wait())
    eng = make_engine(cycle)
    eng.clock.now = when(6)
    started = await eng.reconcile(when(6))
    assert "quick" in started and "late" not in started
    assert row(eng, "late").wait_reason == "capacity" and eng._slots_used() == mc.MAX_CONCURRENT
    gate.set()
    await drain(eng)


# -- sparkline failures -----------------------------------------------------------
async def _night(run, *ticks):
    eng = make_engine(process("sparkline_warm_night"), clock=Clock(), store=MemoryStore())
    raised = []
    with patch.object(cal, "refresh_schedule", AsyncMock()), \
         patch.object(mses, "_warm", run), \
         patch.object(mc.mlog, "alert", lambda r, **k: raised.append(r.task)):
        for n, now in enumerate(ticks):
            await tick(eng, now, boot=n == 0, passes=2)
    return eng, raised


async def test_a_failed_warm_is_alerted():
    run = AsyncMock(side_effect=RuntimeError("down"))
    eng, raised = await _night(run, at(TUE, 0, 30), at(TUE, 0, 35))
    assert row(eng, "sparkline_warm_night", MON).status == "failed"
    assert raised == ["sparkline_warm_night"] and run.await_count == 1


async def test_a_missed_warm_is_quiet():
    run = AsyncMock()
    eng, raised = await _night(run, at(MON, 12), at(TUE, 1))
    assert raised == [] and run.await_count == 0


async def test_a_first_start_in_the_day_raises_no_alert_for_the_gate_warms():
    eng = make_engine(process("sparkline_warm_nonmcx", "sparkline_warm_mcx"), clock=Clock(),
                      store=MemoryStore())
    raised = []
    with patch.object(cal, "refresh_schedule", AsyncMock()), \
         patch.object(mc.mlog, "alert", lambda r, **k: raised.append(r.task)):
        await tick(eng, at(MON, 14), boot=True, passes=3)
    assert {row(eng, k, MON).status for k in ("sparkline_warm_nonmcx", "sparkline_warm_mcx")} == {"missed"}
    assert raised == []


async def test_the_reopen_of_a_done_connect_works_on_the_database_store(db):
    store = DbStore(async_sessionmaker(db, expire_on_commit=False), code="IN")
    await store.ensure(MON, [("ticker_connect", "0800-all-open")])
    await store.update(MON, "ticker_connect", {
        "status": "done", "attempts": 1, "trigger_at": at(MON, 8), "last_started_at": at(MON, 8),
        "last_success_at": at(MON, 8), "alerted_at": at(MON, 8), "last_error": "earlier"})
    eng = mc.Engine(process("ticker_connect"), store, spacing_s=0)
    rows = await store.load([MON])
    with patch.object(sc, "_ticker_restart_done_global", None):
        await eng._reopen((MON, "ticker_connect"), rows, at(MON, 9))
    got = (await store.load([MON]))[(MON, "ticker_connect")]
    assert (got.status, got.attempts, got.alerted_at, got.last_error) == ("pending", 0, None, None)
    assert await store.claim(MON, "ticker_connect", max_attempts=1, seen_attempts=0,
                             trigger_at=at(MON, 8), now=at(MON, 9)) == 1


async def test_a_gate_without_a_session_today_is_not_warmed():
    from backend.api.background_tasks import market_status as ms
    warm = AsyncMock()
    only_mcx = lambda: [{"name": "MCX", "hours_start": at(MON, 9).time()}]
    eng = make_engine(process("sparkline_warm_nonmcx", "sparkline_warm_mcx"),
                      clock=Clock(), store=MemoryStore())
    with patch.object(cal, "refresh_schedule", AsyncMock()), patch.object(mses, "_warm", warm), \
         patch.object(ms, "_get_segments", only_mcx):
        await tick(eng, at(MON, 8), boot=True, passes=2)
        assert warm.await_count == 0
        await tick(eng, at(MON, 9), passes=2)
    assert [c.args for c in warm.await_args_list] == [("MCX-open",)]
    assert row(eng, "sparkline_warm_nonmcx", MON).status == "done"


# -- instrument dumps --------------------------------------------------------------
class Dump:
    def __init__(self, ok=True):
        self.full = AsyncMock(return_value=ok)
        self.chain = AsyncMock(return_value=ok)


def _dumps(dump, installed=None, hydrated=("full", "chain")):
    stack = ExitStack()
    for p in (patch.object(cal, "refresh_schedule", AsyncMock()),
              patch.object(dr, "_warm_instruments", dump.full),
              patch.object(dr, "_warm_chain_instruments", dump.chain),
              patch.dict(dr._INSTALLED_AT, installed or {}, clear=True),
              patch.object(dr, "_HYDRATED", set(hydrated))):
        stack.enter_context(p)
    return stack


async def _run_dumps(dump, *ticks, **kw):
    eng = make_engine(process("instruments", "chain_instruments"),
                      clock=Clock(), store=MemoryStore())
    raised = []
    with _dumps(dump, **kw), patch.object(mc.mlog, "alert", lambda r, **k: raised.append(r.task)):
        for n, now in enumerate(ticks):
            await tick(eng, now, boot=n == 0, passes=2)
    return eng, raised


async def test_a_failed_dump_is_recorded_failed_once_without_a_second_alert():
    dump = Dump(ok=False)
    eng, raised = await _run_dumps(dump, at(MON, 8), at(MON, 8, 2), at(MON, 9))
    assert [row(eng, k, MON).status for k in ("instruments", "chain_instruments")] == ["failed"] * 2
    assert dump.full.await_count == 1 and dump.chain.await_count == 1 and raised == []


async def test_no_dump_beside_the_start_up_load():
    dump = Dump()
    eng, raised = await _run_dumps(dump, at(MON, 8), at(MON, 8, 5), hydrated=())
    assert dump.full.await_count == dump.chain.await_count == 0
    assert row(eng, "instruments", MON).wait_reason == "gate" and raised == []


async def test_a_load_after_the_trigger_is_the_days_dump():
    dump = Dump()
    eng, _ = await _run_dumps(dump, at(MON, 9),
                              installed={"full": at(MON, 8, 30), "chain": at(MON, 7)})
    assert dump.full.await_count == 0 and dump.chain.await_count == 1
    assert row(eng, "instruments", MON).status == "done"


async def test_a_hydration_that_crashed_still_releases_the_gate():
    with patch.object(dr, "_HYDRATED", set()) as done, \
         patch.object(dr.asyncio, "sleep", AsyncMock(side_effect=RuntimeError("boom"))), \
         patch.object(dr, "_run", AsyncMock(return_value=None)):
        for body in (dr._task_instruments, dr._task_chain_instruments):
            with pytest.raises(RuntimeError):
                await body()
        assert done == {"full", "chain"}


async def test_an_empty_chain_answer_is_not_a_success():
    with patch.object(dr, "_cache_peek_chain", lambda _k: None), \
         patch.object(dr, "_run", AsyncMock(return_value=None)):
        assert await dr._warm_chain_instruments() is False
