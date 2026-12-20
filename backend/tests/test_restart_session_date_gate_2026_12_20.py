"""Restart-time snapshot writes are gated on the SESSION date, not the
calendar date (audit F1, 2026-12-20).

`session_date_of()` shifts back 8h, so a restart Mon 00:30 belongs to
Sunday's (non-trading) session and Sat 00:30 to Friday's (trading) one.
Tests use real-shaped exchange_clock cache rows and the real gate
functions; only the broker-touching `_snapshot_fire` and the live
`is_exchange_open` are patched.
"""
from __future__ import annotations

from datetime import date, datetime, time as dtime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

import backend.api.background as bg
from backend.api.helpers import exchange_clock

_IST = ZoneInfo("Asia/Kolkata")
_WD = [0, 1, 2, 3, 4]


def _rows(holiday: date | None = None):
    rows = [
        SimpleNamespace(gate="NON-MCX", date=None, weekdays=_WD, open_time=dtime(9, 15),
                        close_time=dtime(15, 30), snapshot_time=None, exchanges=["NSE"]),
        SimpleNamespace(gate="MCX", date=None, weekdays=_WD, open_time=dtime(9, 0),
                        close_time=dtime(23, 30), snapshot_time=None, exchanges=["MCX"]),
    ]
    if holiday:
        for g in ("NON-MCX", "MCX"):
            rows.append(SimpleNamespace(gate=g, date=holiday, weekdays=None, open_time=None,
                                        close_time=None, snapshot_time=None, exchanges=[]))
    return rows


@pytest.fixture(autouse=True)
def _sentinels():
    bg._snapshot_fired_today["NON-MCX"] = None
    bg._snapshot_fired_today["MCX"] = None
    yield
    bg._snapshot_fired_today["NON-MCX"] = None
    bg._snapshot_fired_today["MCX"] = None


async def _run_startup(monkeypatch, now, rows):
    monkeypatch.setattr(exchange_clock, "_CACHE", rows)
    monkeypatch.setattr(exchange_clock, "_now_ist", lambda: now)
    with patch.object(exchange_clock, "is_exchange_open", return_value=False), \
         patch("backend.api.background._snapshot_fire", new_callable=AsyncMock) as fire:
        await bg._ds_startup_snapshot(now)
    return fire


async def _run_guard(monkeypatch, now, rows):
    monkeypatch.setattr(exchange_clock, "_CACHE", rows)
    monkeypatch.setattr(exchange_clock, "_now_ist", lambda: now)
    with patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now), \
         patch("backend.api.background._sg_recover_close_reset", new_callable=AsyncMock), \
         patch("backend.api.background._sg_recover_nonmcx_close", new_callable=AsyncMock), \
         patch("backend.api.background._sg_recover_mcx_close"), \
         patch("backend.api.background._sg_recover_ticker_connect", new_callable=AsyncMock), \
         patch("backend.api.background._snapshot_fire", new_callable=AsyncMock,
               return_value=True) as fire:
        await bg._session_guard()
    return fire


MON_0030 = datetime(2026, 12, 21, 0, 30, tzinfo=_IST)   # after non-trading Sunday
TUE_0030_AFTER_HOLIDAY = datetime(2026, 12, 29, 0, 30, tzinfo=_IST)  # Mon 28th = holiday
SAT_0030 = datetime(2026, 12, 26, 0, 30, tzinfo=_IST)   # Friday's session
MON_1630 = datetime(2026, 12, 21, 16, 30, tzinfo=_IST)


@pytest.mark.asyncio
async def test_startup_mon_0030_after_sunday_does_not_write(monkeypatch):
    fire = await _run_startup(monkeypatch, MON_0030, _rows())
    fire.assert_not_awaited()


@pytest.mark.asyncio
async def test_startup_tue_0030_after_monday_holiday_does_not_write(monkeypatch):
    fire = await _run_startup(monkeypatch, TUE_0030_AFTER_HOLIDAY, _rows(date(2026, 12, 28)))
    fire.assert_not_awaited()


@pytest.mark.asyncio
async def test_startup_sat_0030_recovers_friday_when_unseeded(monkeypatch):
    fire = await _run_startup(monkeypatch, SAT_0030, _rows())
    fire.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_sat_0030_skips_when_friday_already_settled(monkeypatch):
    bg._snapshot_fired_today["NON-MCX"] = date(2026, 12, 25)
    bg._snapshot_fired_today["MCX"] = date(2026, 12, 25)
    fire = await _run_startup(monkeypatch, SAT_0030, _rows())
    fire.assert_not_awaited()


@pytest.mark.asyncio
async def test_startup_normal_monday_after_close_still_fires(monkeypatch):
    fire = await _run_startup(monkeypatch, MON_1630, _rows())
    fire.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_normal_monday_0900_markets_open_skips(monkeypatch):
    now = datetime(2026, 12, 21, 9, 0, tzinfo=_IST)
    monkeypatch.setattr(exchange_clock, "_CACHE", _rows())
    monkeypatch.setattr(exchange_clock, "_now_ist", lambda: now)
    with patch.object(exchange_clock, "is_exchange_open", return_value=True), \
         patch("backend.api.background._snapshot_fire", new_callable=AsyncMock) as fire:
        await bg._ds_startup_snapshot(now)
    fire.assert_not_awaited()


@pytest.mark.asyncio
async def test_guard_mon_0030_after_sunday_does_not_write_mcx(monkeypatch):
    fire = await _run_guard(monkeypatch, MON_0030, _rows())
    fire.assert_not_awaited()
    assert bg._snapshot_fired_today["MCX"] is None


@pytest.mark.asyncio
async def test_guard_tue_0030_after_monday_holiday_does_not_write_mcx(monkeypatch):
    fire = await _run_guard(monkeypatch, TUE_0030_AFTER_HOLIDAY, _rows(date(2026, 12, 28)))
    fire.assert_not_awaited()


@pytest.mark.asyncio
async def test_guard_sat_0030_recovers_friday_mcx_eod(monkeypatch):
    fire = await _run_guard(monkeypatch, SAT_0030, _rows())
    fire.assert_awaited_once()
    assert fire.await_args.args[0] == "mcx"
    assert bg._snapshot_fired_today["MCX"] == date(2026, 12, 25)


@pytest.mark.asyncio
async def test_guard_normal_tue_0030_after_trading_monday_still_recovers(monkeypatch):
    now = datetime(2026, 12, 22, 0, 30, tzinfo=_IST)
    fire = await _run_guard(monkeypatch, now, _rows())
    fire.assert_awaited_once()
    assert bg._snapshot_fired_today["MCX"] == date(2026, 12, 21)
