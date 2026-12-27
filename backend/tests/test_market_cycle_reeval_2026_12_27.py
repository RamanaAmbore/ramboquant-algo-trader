"""A skipped or blocked row whose cause has gone runs again (framework B.3)."""
from datetime import time as dtime
from unittest.mock import AsyncMock, patch

from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo.market_cycle_store import reset_values
from backend.api.algo.market_cycle_types import MARKET_OPEN_DAYS, Cycle, at
from backend.tests.market_cycle_helpers import DAY, make_engine, row, tick, when


def _cycle(day_rule=None):
    c = Cycle("t")
    kw = {"day_rule": day_rule} if day_rule else {}
    b = c.bucket("b", trigger=at(lambda: dtime(5, 30)), window=at(lambda: dtime(8, 0)), **kw)
    return c, b


async def test_day_opened_by_override_runs_the_skipped_activity():
    c, b = _cycle(MARKET_OPEN_DAYS)
    ran = []

    @b.activity("a")
    async def a(ctx):
        ran.append(1)

    eng = make_engine(c)
    with patch.object(cal, "market_day", AsyncMock(return_value="closed")):
        await tick(eng, when(6))
    assert row(eng, "a").status == "skipped" and not ran
    with patch.object(cal, "market_day", AsyncMock(return_value="open")):
        await tick(eng, when(6, 1), passes=2)
    assert row(eng, "a").status == "done" and ran == [1]


async def test_blocked_child_runs_after_its_failed_parent_is_reset():
    c, b = _cycle()
    fail, ran = [True], []

    @b.activity("parent")
    async def parent(ctx):
        if fail[0]:
            raise RuntimeError("boom")

    @b.activity("child", needs=["parent"])
    async def child(ctx):
        ran.append(1)

    eng = make_engine(c)
    await tick(eng, when(6), passes=3)
    assert row(eng, "child").status == "blocked" and not ran
    fail[0] = False
    await eng.store.update(DAY, "parent", reset_values(when(6, 1)))
    await tick(eng, when(6, 1), passes=3)
    assert row(eng, "child").status == "done" and ran == [1]
