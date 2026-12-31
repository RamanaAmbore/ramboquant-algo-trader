"""Restart catch-up: interrupted attempts, the per-boot attempt, the 05:30 market day
and the store timeouts."""
import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import market_cycle_start as ds
from backend.api.algo import market_cycle_store as st
from backend.api.algo.market_cycle_types import ALWAYS, LATE_ONCE, current_cycle_date
from backend.tests.market_cycle_helpers import (DAY_STARTS_AT, IST, in_cycle, 
    DAY, cycle_with, declare_task, catchup, make_engine, row, tick, when)

pytestmark = pytest.mark.asyncio


def _job(c, key="a", *, fail=False, hang=False, **kw):
    calls = []

    async def run(ctx):
        calls.append(ctx.now)
        if hang and len(calls) <= hang:
            await asyncio.sleep(30)
        if fail:
            raise RuntimeError("x")

    declare_task(c, key, **kw)(run)
    return calls


def _again(eng):
    """A new process over the same table."""
    return make_engine(eng.cycle, clock=eng.clock, store=eng.store)


async def _cut(eng, now):
    eng.clock.now = now
    await eng.reconcile(now)
    await asyncio.sleep(0)
    await eng.cancel_all()


async def test_interrupted_last_attempt_runs_again_past_the_window():
    c = cycle_with()
    calls = _job(c, hang=1, of=catchup(LATE_ONCE, interval_s=1800))
    eng = make_engine(c)
    await _cut(eng, when(7, 59))
    assert (row(eng, "a").status, row(eng, "a").attempts) == ("waiting", 0)
    await tick(_again(eng), when(8, 30), boot=True)
    assert len(calls) == 2 and row(eng, "a").status == "done"


async def test_repeated_interruptions_are_capped_even_with_a_boot_grant():
    c = cycle_with()
    calls = _job(c, hang=99, of=catchup(ALWAYS, 5, interval_s=60))
    eng = make_engine(c)
    for n in range(6):
        eng = _again(eng)
        eng.clock.now = when(6, n)
        await eng.self_heal(when(6, n))
        await asyncio.sleep(0)
        await eng.cancel_all()
    assert len(calls) == 3 and row(eng, "a").status == "failed"


@pytest.mark.parametrize("boot_retry,expected", [(True, 3), (False, 1)])
async def test_a_failed_row_gets_one_attempt_per_boot_only_when_declared(boot_retry, expected):
    c = cycle_with()
    calls = _job(c, fail=True, of=catchup(ALWAYS, boot=boot_retry))
    eng = make_engine(c)
    await tick(eng, when(6), boot=True)
    for hour in (9, 10):                                   # past the window
        eng = _again(eng)
        await tick(eng, when(hour), boot=True, passes=3)
        await tick(eng, when(hour, 30), passes=2)
    assert len(calls) == expected and row(eng, "a").status == "failed"


async def test_a_failed_boot_pass_is_repeated_on_the_next_beat():
    c = cycle_with()
    calls = _job(c, fail=True, of=catchup(ALWAYS))
    eng = make_engine(c)
    await tick(eng, when(6), boot=True)
    eng = _again(eng)
    with patch.object(eng.store, "load", AsyncMock(side_effect=OSError)):
        await eng.self_heal(when(9))
    await tick(eng, when(9, 1))
    assert len(calls) == 2


async def test_first_run_after_midnight_raises_no_missed_for_yesterday():
    c = cycle_with()
    _job(c)
    eng = make_engine(c)
    await tick(eng, when(10), boot=True)
    assert (DAY - timedelta(days=1), "a") not in eng.store.rows
    assert row(eng, "a").status == "missed"                # today's own window is closed


async def test_before_0530_the_previous_date_is_the_market_day():
    assert current_cycle_date(when(5, 29), IST, DAY_STARTS_AT) == DAY - timedelta(days=1)
    assert current_cycle_date(when(5, 30), IST, DAY_STARTS_AT) == DAY


async def test_content_past_its_calendar_date_is_recorded_quietly():
    c = cycle_with()
    calls = _job(c, fail=True, of=catchup(ALWAYS, 9, interval_s=1800))
    eng = make_engine(c)
    await tick(eng, when(6))
    eng = _again(eng)
    await tick(eng, when(1, day=DAY + timedelta(days=1)), boot=True)
    r = row(eng, "a")
    assert (r.status, r.alerted_at, len(calls)) == ("not_applicable", None, 1)


async def test_which_tasks_retry_on_boot():
    import backend.api.algo.market_cycle_close  # noqa: F401  registers the price tasks
    import backend.api.algo.market_cycle_pnl  # noqa: F401  (#131: fill reconcile)
    import backend.api.algo.market_cycle_maint as maint  # noqa: F401
    import backend.api.algo.market_cycle_open  # noqa: F401
    acts = ds.start.cycle.tasks
    closes = {f"price_{kind}_{m}" for kind in ("close", "settle")
              for m in ("nse", "nfo", "cds", "mcx")}
    assert {k for k, a in acts.items() if a.catchup.boot} == {
        "calendar_refresh", "content_market", "content_news", "content_outlook", "content_digest",
        "price_fill",
        "prev_close_marker", "draft_sweep", "trade_fill_reconcile"} | closes | {              # #141: close prices; #136: maintenance
        k for k, a in acts.items()
        if a.stage == maint.maint.key and k != "sparkline_warm_night"}   # a warm is `once`


async def test_a_hung_store_call_ends_the_pass(monkeypatch):
    monkeypatch.setattr(st, "DB_TIMEOUT_S", 0.01)

    async def hang(*a, **k):
        await asyncio.sleep(30)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        execute = hang

    with pytest.raises(asyncio.TimeoutError):
        await st.DbStore(Session, code="IN").load([DAY])


async def test_health_reports_the_heartbeat_age():
    from backend.api.algo import market_cycle
    from backend.shared.helpers.date_time_utils import timestamp_indian
    eng = market_cycle.engine()
    with patch.object(eng, "last_pass_at", None):
        assert market_cycle.heartbeat_age() is None
    with patch.object(eng, "last_pass_at", timestamp_indian() - timedelta(seconds=90)):
        assert 89 < market_cycle.heartbeat_age() < 120


async def test_hydration_wait_is_bounded(monkeypatch):
    from backend.api.background_tasks import market_cycle_task as task
    eng = AsyncMock()
    eng.cycle = in_cycle(waits_for="hydration", wait_s=0.01)
    hydration = asyncio.create_task(asyncio.sleep(30))
    with patch.object(task.market_cycle, "engine", return_value=eng):
        await asyncio.wait_for(task.run_market_cycle({"hydration": hydration}), 2)
    eng.self_heal.assert_awaited_once()
    assert not hydration.cancelled()
    hydration.cancel()


async def test_a_hung_schedule_refresh_does_not_stop_the_pass(monkeypatch):
    from backend.api.algo import market_cycle_calendar as cal
    from backend.api.helpers import exchange_clock

    async def hang():
        await asyncio.sleep(30)

    monkeypatch.setattr(cal, "SCHEDULE_TIMEOUT_S", 0.01)
    monkeypatch.setattr(exchange_clock, "refresh", hang)
    c = cycle_with()
    calls = _job(c)
    await tick(make_engine(c), when(6))
    assert len(calls) == 1


async def test_yesterdays_pending_row_closes_quietly_after_an_outage():
    c = cycle_with()
    calls = _job(c)
    eng = make_engine(c)
    await tick(eng, when(5))                               # pending, then the server is down
    await tick(_again(eng), when(10, day=DAY + timedelta(days=1)), boot=True)
    r = row(eng, "a")
    assert (r.status, r.alerted_at) == ("not_applicable", None) and not calls


async def test_a_grant_whose_write_failed_is_made_by_the_next_pass():
    c = cycle_with()
    calls = _job(c, fail=True, of=catchup(ALWAYS))
    eng = make_engine(c)
    await tick(eng, when(6), boot=True)
    eng = _again(eng)
    with patch.object(eng.store, "update", AsyncMock(side_effect=OSError)):
        await eng.self_heal(when(9))
    await tick(eng, when(9, 1))
    assert len(calls) == 2
