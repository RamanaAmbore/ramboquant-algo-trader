"""#122 (G12): a cold instruments cache is warmed before the expiry gate reads
it, so the gate decides on the real expiry date, not the parser's guess."""
import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api import cache
from backend.api.algo import instruments_warm as warm
from backend.api.algo.grammar import _parsed_or_none
from backend.api.algo.grammar_tokens.metric_is_expiry_preclose_alert_window import (
    _is_exchange_expiring_exactly_today,
)

# Made-up listing earlier than the parser's monthly guess for this symbol.
SYM = "GOLDM26DEC130000CE"
REAL = "2026-12-22"
ROWS = [{"exchange": "MCX", "tradingsymbol": SYM}]


@pytest.fixture(autouse=True)
def _cold():
    saved = cache._store.pop("instruments", None)
    warm._task = None
    yield
    cache._store.pop("instruments", None)
    if saved is not None:
        cache._store["instruments"] = saved


def _fetcher(calls, delay=0.0):
    async def _load():
        calls.append(1)
        await asyncio.sleep(delay)
        items = [SimpleNamespace(s=SYM, x=REAL)]
        cache._store["instruments"] = (float("inf"), SimpleNamespace(items=items))
        return items
    return _load


def _gate():
    ctx = SimpleNamespace(position_rows=ROWS,
                          now=datetime(2026, 12, 22, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata")))
    return _is_exchange_expiring_exactly_today(ctx, "MCX")


@pytest.mark.asyncio
async def test_cold_cache_is_warmed_and_the_gate_uses_the_real_expiry():
    assert str(_parsed_or_none(SYM)["expiry"]) != REAL
    calls: list = []
    with patch("backend.api.algo.derivatives._load_instruments_items", _fetcher(calls)):
        await warm.warm_instruments_on_miss(ROWS)
        await warm.warm_instruments_on_miss(ROWS)          # warm now: no refetch
    assert calls == [1]
    assert _gate() is True


def test_characterise_the_cold_gate_misses_the_real_expiry_day():
    assert _gate() is False


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [None, [], [{"exchange": "NSE", "tradingsymbol": "RELIANCE"}]])
async def test_no_fetch_without_fo_positions(rows):
    calls: list = []
    with patch("backend.api.algo.derivatives._load_instruments_items", _fetcher(calls)):
        await warm.warm_instruments_on_miss(rows)
    assert calls == []


@pytest.mark.asyncio
async def test_slow_download_does_not_hold_the_cycle_and_is_not_cancelled():
    calls: list = []
    with patch("backend.api.algo.derivatives._load_instruments_items", _fetcher(calls, 0.05)):
        await warm.warm_instruments_on_miss(ROWS, wait_seconds=0.01)
        assert not warm._is_warm()
        await warm.warm_instruments_on_miss(ROWS, wait_seconds=1)   # joins the same task
    assert calls == [1] and warm._is_warm()


@pytest.mark.asyncio
async def test_failed_download_never_raises():
    with patch("backend.api.algo.derivatives._load_instruments_items",
               AsyncMock(side_effect=RuntimeError("down"))):
        await warm.warm_instruments_on_miss(ROWS)
    assert not warm._is_warm()


@pytest.mark.asyncio
async def test_live_close_action_warms_before_its_gate():
    from backend.api.algo import actions_live
    order: list = []

    async def _warm(rows, *a, **k):
        order.append(("warm", rows))

    def _exchanges(*a, **k):
        order.append(("gate", None))
        return set()                                   # nothing in window: returns here

    with patch.object(warm, "warm_instruments_on_miss", _warm), \
         patch("backend.api.algo.grammar_tokens.metric_is_expiry_preclose_alert_window."
               "_expiry_preclose_exchanges", _exchanges):
        await actions_live._action_live_expiry_auto_close(
            SimpleNamespace(slug="x", id=1), {"position_rows": ROWS}, {})
    assert order == [("warm", ROWS), ("gate", None)]


def test_live_agent_cycle_warms_before_run_cycle():
    import inspect
    from backend.api.background_tasks import perf_refresh
    src = inspect.getsource(perf_refresh._perf_run_agent_engine)
    assert src.index("await warm_instruments_on_miss(position_rows)") < src.index("await run_cycle(")
