"""The close reset (prev-close-fix marker) is the SSOT of the daily refresh schedule, so it
must run on market-open days only (operator, 2026-12-27). `get_nse_open_time()` falls back to
08:00 on a bare weekend, so the 08:00 tick and the startup recovery wrote the marker every
Saturday and Sunday and the P&L refresh would have followed it."""
from datetime import date, datetime, time as dtime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.background_tasks import session_cycle as sc

_IST = ZoneInfo("Asia/Kolkata")
SUN, MON = date(2026, 12, 27), date(2026, 12, 28)


def _now(d):
    return datetime(d.year, d.month, d.day, 8, 0, 5, tzinfo=_IST)


@pytest.mark.asyncio
@pytest.mark.parametrize("day,trading,written", [(SUN, False, 0), (MON, True, 1)])
async def test_the_08_00_tick_writes_the_marker_on_market_days_only(day, trading, written):
    done = [None]
    with patch.object(sc.exchange_clock, "get_nse_open_time", return_value=dtime(8, 0)), \
         patch.object(sc, "_draft_sweep_is_trading_day", AsyncMock(return_value=trading)), \
         patch.object(sc, "_pcf_marker_date", AsyncMock(return_value=None)), \
         patch.object(sc, "_pcf_eod_already_fired_today", AsyncMock(return_value=False)), \
         patch.object(sc, "_pcf_mark_done", AsyncMock()) as mark:
        await sc._ds_tick_prev_close_fix(_now(day), day, done)
    assert mark.await_count == written and (done[0] == day) == bool(written)


@pytest.mark.asyncio
@pytest.mark.parametrize("day,trading,written", [(SUN, False, 0), (MON, True, 1)])
async def test_the_startup_recovery_writes_the_marker_on_market_days_only(day, trading, written):
    now = _now(day)
    with patch.object(sc, "_draft_sweep_is_trading_day", AsyncMock(return_value=trading)), \
         patch.object(sc, "_pcf_marker_date", AsyncMock(return_value=None)), \
         patch.object(sc, "_pcf_eod_already_fired_today", AsyncMock(return_value=False)), \
         patch.object(sc, "_pcf_mark_done", AsyncMock()) as mark:
        await sc._sg_recover_close_reset(now, now.time())
    assert mark.await_count == written
