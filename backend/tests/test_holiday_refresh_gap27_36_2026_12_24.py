"""GAP-27 / GAP-36 (#25 Sprint 3): the 05:30 holiday refresh keeps manual
market_holidays rows in Tier 1 and does not mark a give-up as done."""
import asyncio
from datetime import date, datetime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.background_tasks import data_refresh as dr
from backend.api.background_tasks.holiday_refresh_util import refresh_complete

_IST = ZoneInfo("Asia/Kolkata")
FEED = {date(2026, 12, 25)}
MANUAL = date(2026, 12, 31)


async def _run_one_cycle(feed, prev, hour):
    mirrored = {}
    marked = AsyncMock()
    now = datetime(2026, 12, 24, hour, 0, tzinfo=_IST)

    async def _cancel(*_a, **_k):
        raise asyncio.CancelledError

    from backend.brokers import broker_apis as ba
    with patch.object(dr, "timestamp_indian", lambda: now), \
         patch.object(dr, "conn_service_enabled", lambda: True), \
         patch.object(dr, "_hr_marker_date", AsyncMock(return_value=None)), \
         patch.object(dr, "_hr_mark_done", marked), \
         patch.object(dr, "_startup_spawn_window_open", lambda _n: False), \
         patch.object(dr, "_spawn_daily_pnl_sync", lambda: None), \
         patch.object(dr, "_resolve_market_status_today", AsyncMock()), \
         patch.object(dr.exchange_clock, "load_today_open_time", AsyncMock()), \
         patch.object(ba, "_fetch_holidays_from_nse", lambda _e: set(feed)), \
         patch.object(ba, "_read_market_holidays_async", AsyncMock(return_value=set(prev))), \
         patch.object(ba, "_upsert_market_holidays_coro", AsyncMock(return_value=1)), \
         patch.object(ba, "_mirror_to_holidays_store", lambda e, h: mirrored.__setitem__(e, set(h))), \
         patch.object(ba, "_fetch_mcx_evening_closed_dates", lambda: None), \
         patch.object(ba, "_sync_mcx_dst_close_time_coro", AsyncMock(return_value=None)), \
         patch.object(ba, "warm_special_sessions_cache", AsyncMock()), \
         patch.object(dr.asyncio, "sleep", _cancel):
        with pytest.raises(asyncio.CancelledError):
            await dr._task_holiday_refresh()
    return mirrored, marked


@pytest.mark.asyncio
async def test_manual_holiday_survives_tier1_mirror():
    mirrored, marked = await _run_one_cycle(FEED, FEED | {MANUAL}, hour=6)
    assert MANUAL in mirrored["NSE"] and FEED <= mirrored["NSE"]
    marked.assert_awaited()


@pytest.mark.asyncio
async def test_give_up_after_0800_is_not_marked_done():
    _mirrored, marked = await _run_one_cycle(set(), set(), hour=9)
    marked.assert_not_awaited()


def test_refresh_complete():
    assert refresh_complete({"NSE": (True, 3)}) is True
    assert refresh_complete({"NSE": (True, 3), "MCX": (False, 0)}) is False
    assert refresh_complete({}) is False and refresh_complete(None) is False


def test_invalidate_clears_tier2():
    from backend.brokers import broker_apis as ba
    from backend.api.persistence import holidays_store
    ba._HOLIDAY_CACHE["NSE"] = (date(2026, 12, 24), FEED)
    ba._HOLIDAY_CACHE["MCX"] = (date(2026, 12, 24), FEED)
    assert holidays_store.drop_tier2("NSE") == 1
    assert "NSE" not in ba._HOLIDAY_CACHE and "MCX" in ba._HOLIDAY_CACHE
    holidays_store.drop_tier2()
    assert not ba._HOLIDAY_CACHE
