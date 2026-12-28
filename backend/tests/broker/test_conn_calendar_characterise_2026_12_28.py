"""Characterisation: conn_service calendar answers with NO exchange_schedule date
override (#142 S2c). Written against the pre-change code; must stay green."""
from __future__ import annotations

from datetime import date, datetime, time
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.brokers.service import calendar_gate as cg
from backend.brokers.service import schedule_gate as sg

_IST = ZoneInfo("Asia/Kolkata")
SEGMENTS = {
    "equity": {"holiday_exchange": "NSE", "hours_start": "09:15", "hours_end": "15:30",
               "exchanges": ["NSE", "BSE", "NFO", "BFO", "CDS", "BCD"]},
    "commodity": {"holiday_exchange": "MCX", "hours_start": "09:00", "hours_end": "23:30",
                  "exchanges": ["MCX", "NCO"], "evening_open_on_holidays": True},
}
TUE = date(2026, 10, 20)
SAT = date(2026, 10, 17)
DEFAULT_MCX = [{"date": None, "weekdays": None, "open_time": time(8, 0),
                "close_time": time(23, 30), "is_open": True}]


@pytest.fixture(autouse=True)
def _reset():
    def _clear():
        cg._mcx_gate_bounds_cache = None
        sg.reset()

    _clear()
    # No dated exchange_schedule row.
    with patch.object(cg, "_segments_config", return_value=SEGMENTS), \
         patch.object(sg, "_read_dated_rows", new=AsyncMock(return_value=[])):
        yield
    _clear()


def _world(*, holidays=(), special=None, extra=(), rows=DEFAULT_MCX, now=None):
    patches = [
        patch("backend.brokers.broker_apis._read_market_holidays_async",
              new=AsyncMock(return_value=set(holidays))),
        patch("backend.brokers.broker_apis._read_special_sessions_async",
              new=AsyncMock(side_effect=lambda ex, d: list((special or {}).get(ex, [])))),
        patch("backend.brokers.broker_apis._read_exchange_schedule_rows_async",
              new=AsyncMock(return_value=rows)),
        patch.object(cg, "_conn_extra_trading_days", new=AsyncMock(return_value=set(extra))),
    ]
    if now is not None:
        patches.append(patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                             return_value=now))
    return patches


class _Multi:
    def __init__(self, patches):
        self.patches = patches

    def __enter__(self):
        for p in self.patches:
            p.start()

    def __exit__(self, *a):
        for p in reversed(self.patches):
            p.stop()


def _at(day, h, m=0):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=_IST)


@pytest.mark.parametrize("day,holidays,special,extra,expected", [
    (TUE, (), None, (), "open"),
    (SAT, (), None, (), "closed"),
    (TUE, (TUE,), None, (), "open"),  # MCX evening opens on a weekday holiday
    (SAT, (), {"NSE": [{"date": SAT, "start": time(10), "end": time(11)}]}, (), "open"),
    (SAT, (), None, (SAT,), "open"),
])
async def test_day_verdict(day, holidays, special, extra, expected):
    with _Multi(_world(holidays=holidays, special=special, extra=extra)):
        assert await cg.conn_calendar_verdict(day) == expected


@pytest.mark.parametrize("day,h,m,holidays,special,expected", [
    (TUE, 10, 0, (), None, True),
    (TUE, 20, 0, (), None, True),
    (TUE, 23, 45, (), None, False),
    (SAT, 10, 0, (), None, False),
    (TUE, 10, 0, (TUE,), None, False),
    (TUE, 18, 0, (TUE,), None, True),
    (SAT, 10, 30, (), {"NSE": [{"date": SAT, "start": time(10), "end": time(11)}]}, True),
])
async def test_segment_open_now(day, h, m, holidays, special, expected):
    with _Multi(_world(holidays=holidays, special=special, now=_at(day, h, m))):
        assert await cg.any_segment_open_now() is expected


@pytest.mark.parametrize("h,m,expected", [
    (7, 59, True), (8, 0, False), (23, 30, False), (23, 31, True)])
async def test_quiet_window_default(h, m, expected):
    with _Multi(_world(now=_at(TUE, h, m))):
        assert await cg.ticker_quiet_window_now() is expected


async def test_quiet_window_db_failure_uses_dst_default():
    with patch("backend.brokers.broker_apis._read_exchange_schedule_rows_async",
               new=AsyncMock(side_effect=RuntimeError("db down"))), \
         patch("backend.shared.helpers.date_time_utils.timestamp_indian",
               return_value=_at(TUE, 12)):
        assert await cg.ticker_quiet_window_now() is False
