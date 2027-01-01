"""#153: a daily series that stops a few days short must fetch the completed
sessions it lacks, even when the gap is no longer than a holiday cluster."""
from __future__ import annotations

from datetime import date, datetime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.persistence import ohlcv_store as store

MON_21, SUN_27, MON_28 = date(2026, 12, 21), date(2026, 12, 27), date(2026, 12, 28)
HOLIDAYS = {date(2026, 12, 25)}
NOW = datetime(2026, 12, 28, 12, tzinfo=ZoneInfo("Asia/Kolkata"))


def _bar(d: date) -> dict:
    return {"date": d.isoformat(), "open": 1.0, "high": 1.0, "low": 1.0,
            "close": 1.0, "volume": 1}


async def _fetch(symbol: str, have: list[date], broker_bars: list[date], *,
                 holidays=HOLIDAYS, to_d=SUN_27):
    calls: list = []

    async def slice_(sym, exch, s_from, s_to, today):
        calls.append((s_from, s_to))
        return [_bar(d) for d in broker_bars]
    with patch.object(store._ohlcv_store, "_db_fetch_existing",
                      AsyncMock(return_value=[_bar(d) for d in have])), \
            patch.object(store._ohlcv_store, "_fetch_slice", slice_), \
            patch.object(store, "timestamp_indian", return_value=NOW), \
            patch("backend.brokers.broker_apis.fetch_holidays", return_value=holidays):
        bars = await store.get_or_fetch_daily(
            symbol, "NSE", MON_21, to_d, bypass_cache=False)
    return calls, [b["date"] for b in bars]


@pytest.fixture(autouse=True)
def _clean():
    store._ohlcv_store._mem_cache.clear()
    store._EMPTY_TAILS.clear()
    yield
    store._ohlcv_store._mem_cache.clear()
    store._EMPTY_TAILS.clear()


@pytest.mark.asyncio
async def test_a_six_day_tail_with_completed_sessions_is_fetched():
    calls, dates = await _fetch("NIFTY 50", [MON_21], [date(2026, 12, 24)])
    assert calls == [(date(2026, 12, 22), SUN_27)]
    assert dates[-1] == "2026-12-24"


@pytest.mark.asyncio
async def test_weekend_and_holiday_only_tail_is_not_fetched():
    calls, _ = await _fetch("NIFTY 50", [MON_21, date(2026, 12, 24)], [])
    assert calls == []


@pytest.mark.asyncio
async def test_an_empty_answer_is_not_asked_again_at_once():
    first, _ = await _fetch("DEADFUT", [MON_21], [])
    second, dates = await _fetch("DEADFUT", [MON_21], [])
    assert first and second == []
    assert dates == ["2026-12-21"]


@pytest.mark.asyncio
async def test_todays_unfinished_bar_does_not_count_as_missing():
    calls, _ = await _fetch("NIFTY 50", [MON_21, date(2026, 12, 24)], [], to_d=MON_28)
    assert calls == []
