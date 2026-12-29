"""#133 / #143: a hung 08:00 task is cut, so it cannot keep the P&L sync marker waiting."""
import asyncio
import copy
import dataclasses
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_open as op
from backend.api.algo.market_cycle_types import OPEN
from backend.api.background_tasks import session_cycle
from backend.tests.market_cycle_helpers import DAY, make_engine, row, tick, when


def reset_cycle(limit_s):
    cycle = copy.copy(mc.engine().cycle)
    cycle.tasks = {k: dataclasses.replace(t, limit_s=limit_s) for k, t in cycle.tasks.items()
                   if t.stage == "0800-all-open"}
    return cycle


def test_both_reset_tasks_declare_a_limit():
    tasks = mc.engine().cycle.tasks
    assert {tasks[k].limit_s for k in ("prev_close_marker", "draft_sweep")} == {op.LIMIT_S}


@pytest.mark.asyncio
async def test_a_hung_marker_is_cut_and_a_later_attempt_writes_it():
    marked, hang = [], [True]

    async def transition(d):
        if hang:
            hang.pop()
            await asyncio.Event().wait()
        marked.append(d)

    async def marker(name):
        return marked[-1] if marked else None

    async def not_fired(d):
        return False

    async def no_sweep():
        return None

    eng = make_engine(reset_cycle(0.05))
    with patch.object(session_cycle, "_pcf_transition", transition), \
         patch.object(session_cycle, "_pcf_eod_already_fired_today", not_fired), \
         patch.object(session_cycle, "_run_draft_sweep", no_sweep), \
         patch.object(op, "marker_date", marker), \
         patch.object(cal, "market_day", AsyncMock(return_value=OPEN)), \
         patch.object(cal, "refresh_schedule", AsyncMock()):
        await tick(eng, when(8, 0))
        r = row(eng, "prev_close_marker")
        assert (r.status, r.wait_reason) == ("waiting", "retry"), r
        assert r.last_error.startswith("timeout") and not marked
        await tick(eng, when(8, 0) + timedelta(minutes=31))
    assert marked == [DAY] and row(eng, "prev_close_marker").status == "done"
