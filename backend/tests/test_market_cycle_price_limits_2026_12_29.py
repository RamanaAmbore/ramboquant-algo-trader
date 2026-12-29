"""#160: the close-price tasks and `calendar_refresh` have a time limit. A hung one is cut,
alerted, retried and gives its run slot back; a cut never splits the held-book write."""
from __future__ import annotations

import asyncio
import copy
import dataclasses
import threading
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import price_capture as pc
from backend.api.algo.market_cycle_types import OPEN
from backend.api.background_tasks import holiday_calendar as hc
from backend.tests.market_cycle_helpers import Clock, make_engine, row, tick, when

pytestmark = pytest.mark.asyncio

PRICE = tuple(f"price_{kind}_{m}" for kind in ("close", "settle")
              for m in ("nse", "nfo", "cds", "mcx"))


def test_every_price_task_and_the_calendar_refresh_declare_a_limit():
    tasks = mc.engine().cycle.tasks
    assert {tasks[k].limit_s for k in PRICE if "close" in k} == {900}
    assert {tasks[k].limit_s for k in PRICE if "settle" in k} == {1800}
    assert tasks["price_fill"].limit_s == 1800 and tasks["calendar_refresh"].limit_s == 900


@pytest.mark.parametrize("key", ["price_fill", "calendar_refresh"])
async def test_a_hung_body_is_cut_alerted_retried_and_frees_its_slot(key):
    cycle = copy.copy(mc.engine().cycle)
    task = cycle.tasks[key]

    async def hang(ctx):
        await asyncio.Event().wait()

    cycle.tasks = {key: dataclasses.replace(task, run=hang, done=None, limit_s=0.05)}
    eng = make_engine(cycle, clock=Clock())
    raised = []
    with patch.object(cal, "refresh_schedule", AsyncMock()), \
         patch.object(cal, "market_day", AsyncMock(return_value=OPEN)), \
         patch.object(mc.mlog, "alert", lambda r, **k: raised.append((r.task, k.get("event")))):
        await tick(eng, when(5, 30), boot=True)
        r = row(eng, key)
        assert (r.status, r.wait_reason, r.attempts) == ("waiting", "retry", 1)
        assert r.last_error.startswith("timeout") and eng._slots_used() == 0
        first = list(raised)
        await tick(eng, when(6, 1))
    assert row(eng, key).attempts == 2
    # one warning per run (`price_fill` also owes yesterday's), none for the retry
    assert first and set(first) == {(key, "market_cycle_task_overrun")} and raised == first


async def test_a_hung_quote_keeps_its_own_thread():
    release = threading.Event()
    broker = MagicMock()
    broker.quote = lambda keys: release.wait(30) and {}
    try:
        with patch("backend.brokers.registry.get_market_data_broker", lambda: broker):
            for _ in range(3):
                with pytest.raises(asyncio.TimeoutError):
                    await asyncio.wait_for(pc.fetch_prices({("NSE", "ABC")}), 0.05)
        assert await asyncio.wait_for(asyncio.to_thread(lambda: 1), 1) == 1
    finally:
        release.set()


async def test_a_cut_lets_the_held_book_write_finish():
    from backend.api.algo import daily_snapshot, expiry_freeze
    from backend.api.helpers import exchange_clock
    started, release, finished = asyncio.Event(), asyncio.Event(), []
    day = when(16).date()

    async def write(**_):
        started.set()
        await release.wait()
        finished.append(True)
        return {"errors": []}

    with ExitStack() as stack:
        for p in (patch.object(pc.ps, "may_store", AsyncMock(return_value=True)),
                  patch.object(pc, "_settle_time", AsyncMock(return_value=when(15, 45))),
                  patch.object(pc, "clock", lambda: when(16)),
                  patch.object(pc.ps, "last_session", AsyncMock(return_value=day)),
                  patch.object(exchange_clock, "is_exchange_open", lambda _m: False),
                  patch.object(expiry_freeze, "session_date_of", lambda _n: day),
                  patch.object(pc, "_accounts_to_write", AsyncMock(return_value=["A1"])),
                  patch.object(daily_snapshot, "snapshot_daily_book", write)):
            stack.enter_context(p)
        cut = asyncio.ensure_future(pc.complete_held_book("NSE", day))
        await asyncio.wait_for(started.wait(), 1)
        cut.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cut
        assert finished == []
        release.set()
        for _ in range(3):
            await asyncio.sleep(0)
    assert finished == [True]


async def test_a_calendar_round_cut_midway_resumes_with_the_pending_exchanges():
    seen = []
    hung = asyncio.Event()

    async def refresh(exch):
        seen.append(exch)
        if exch == "MCX" and seen.count("MCX") == 1:
            await hung.wait()
        return True, 1

    day = when(6).date()
    with patch.object(hc, "_RUN", {}), patch.object(hc, "_refresh_once", refresh), \
         patch.object(hc, "_exchanges_to_refresh", lambda: ["NSE", "MCX"]), \
         patch.object(hc.exchange_clock, "load_today_open_time", AsyncMock()), \
         patch.object(hc, "_resolve_market_status_today", AsyncMock()), \
         patch("backend.brokers.broker_apis.warm_special_sessions_cache", AsyncMock()), \
         patch.object(hc, "_refresh_tokens", MagicMock()), \
         patch.object(hc, "_hr_mark_done", AsyncMock()) as mark:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(hc.calendar_refresh_pass(day), 0.05)
        mark.assert_not_awaited()
        seen_before = seen.count("NSE")
        await hc.calendar_refresh_pass(day)
    # a finished exchange is not fetched again (set order decides whether NSE ran first)
    assert seen.count("NSE") == max(seen_before, 1) and seen.count("MCX") == 2
    mark.assert_awaited_once_with(day)
