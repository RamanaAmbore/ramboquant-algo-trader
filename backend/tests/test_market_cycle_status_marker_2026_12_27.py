"""A status report that was sent is never sent again, whatever happens to its marker;
a failed send or a paused agent keeps the normal retries."""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import market_cycle
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_day_start as ds
from backend.api.algo.market_cycle_types import Cycle
from backend.api.background_tasks import session_cycle as sc
from backend.tests.market_cycle_helpers import DAY, Clock, make_engine, row, tick, when

pytestmark = pytest.mark.asyncio


async def _run(mark, *, active=True, restarts=False, stored=lambda _k: None):
    send = AsyncMock()
    full = market_cycle.engine().cycle
    only = Cycle("s")
    only.bucket("day_start", trigger=ds.day_start.trigger, window=ds.day_start.window)
    only.activities["market_status_report"] = full.activities["market_status_report"]
    eng = make_engine(only, clock=Clock(when(6)))
    with patch.object(cal, "refresh_schedule", AsyncMock()), \
         patch.object(ds, "marker_date", AsyncMock(side_effect=stored)), \
         patch.object(sc, "_msr_mark_done", mark), \
         patch.object(sc, "_market_status_agent_is_active", AsyncMock(return_value=active)), \
         patch.object(ds, "_MARK_PAUSE_S", 0), \
         patch("backend.api.algo.actions_live._action_live_send_market_status", send), \
         patch("backend.shared.helpers.utils.is_engine_idle", return_value=False):
        for m in (0, 6, 12, 18):
            if restarts and m:
                eng = make_engine(only, clock=eng.clock, store=eng.store)
            await tick(eng, when(6, m), boot=restarts)
    return send, row(eng, "market_status_report")


@pytest.mark.parametrize("restarts", [False, True])
async def test_marker_write_failure_never_resends(restarts):
    mark = AsyncMock(side_effect=RuntimeError("db"))
    send, r = await _run(mark, restarts=restarts)
    send.assert_awaited_once()
    assert r.status == "failed" and "sent" in r.last_error, r
    assert mark.await_count == 3


async def test_hung_marker_write_never_resends():
    async def hang(_d):
        await asyncio.sleep(3600)

    with patch.object(ds, "_MARK_TIMEOUT_S", 0.01):
        send, r = await _run(AsyncMock(side_effect=hang))
    send.assert_awaited_once()
    assert r.status == "failed", r


async def test_marker_write_is_retried_before_giving_up():
    seen = []

    async def flaky(d):
        seen.append(d)
        if len(seen) < 2:
            raise RuntimeError("db")

    send, r = await _run(AsyncMock(side_effect=flaky),
                         stored=lambda _k: DAY if len(seen) > 1 else None)
    send.assert_awaited_once()
    assert seen == [DAY, DAY] and r.status == "done", r


async def test_paused_agent_marker_failure_keeps_retrying():
    mark = AsyncMock(side_effect=RuntimeError("db"))
    send, _ = await _run(mark, active=False)
    send.assert_not_awaited()
    assert mark.await_count == 3        # one per attempt
