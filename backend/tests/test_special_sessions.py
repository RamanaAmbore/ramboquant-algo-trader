"""Special sessions are `exchange_schedule` date rows (#98).

The scenarios of the retired `market_special_sessions` store, run on the rows
its migration makes: a special session beats the holiday list, weekends and the
usual hours, its window is half-open, and other dates keep the calendar.
"""
from __future__ import annotations

import time as time_mod
from datetime import date, datetime, time as dtime
from zoneinfo import ZoneInfo

import pytest

from backend.api.helpers import exchange_clock as ec
from backend.brokers import broker_apis
from backend.shared.helpers import market_probe
from backend.shared.helpers.date_time_utils import _segment_is_open, is_trading_day
from backend.tests.session_rows import migrated

IST = ZoneInfo("Asia/Kolkata")
EQ = {"holiday_exchange": "NSE", "sessions": [{"start": "09:15", "end": "15:30"}],
      "hours_start": "09:15", "hours_end": "15:30"}
MCX = {"holiday_exchange": "MCX", "sessions": [{"start": "09:00", "end": "23:30"}],
       "hours_start": "09:00", "hours_end": "23:30", "evening_open_on_holidays": True}

MUHURAT = date(2026, 11, 8)  # Sunday
NSE_SPECIAL = [{"date": MUHURAT, "start": dtime(14, 20), "end": dtime(15, 40)}]
MCX_SPECIAL = [{"date": MUHURAT, "start": dtime(14, 20), "end": dtime(15, 30)}]


def _at(day: date, h: int, m: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, h, m, tzinfo=IST)


@pytest.fixture
def schedule(monkeypatch):
    """Call with old-style specials to load their rows; `holidays` is mutable."""
    holidays: set = set()
    monkeypatch.setattr(broker_apis, "fetch_holidays", lambda exch="NSE": holidays)
    monkeypatch.setattr(market_probe, "probe_market_active", lambda exch: False)
    monkeypatch.setattr(ec, "_cache_loaded_at", time_mod.monotonic())
    monkeypatch.setattr(ec, "_CACHE", [])

    def load(**specials):
        monkeypatch.setattr(ec, "_CACHE", migrated(specials))

    load.holidays = holidays
    return load


@pytest.mark.parametrize("h,m,expected", [
    (9, 15, False), (12, 0, False), (14, 19, False), (14, 20, True), (15, 0, True),
    (15, 39, True), (15, 40, False), (16, 0, False), (18, 0, False), (23, 30, False),
])
def test_special_window_on_a_sunday_holiday(schedule, h, m, expected):
    schedule.holidays.add(MUHURAT)
    schedule(NSE=NSE_SPECIAL)
    assert _segment_is_open(EQ, _at(MUHURAT, h, m)) is expected


def test_each_gate_has_its_own_window(schedule):
    schedule(NSE=NSE_SPECIAL, MCX=MCX_SPECIAL)
    assert _segment_is_open(MCX, _at(MUHURAT, 15, 0))
    assert not _segment_is_open(MCX, _at(MUHURAT, 15, 30))
    assert _segment_is_open(EQ, _at(MUHURAT, 15, 30))


def test_special_evening_window_beats_usual_hours(schedule):
    day = date(2026, 11, 3)
    assert not _segment_is_open(EQ, _at(day, 18, 30))
    schedule(NSE=[{"date": day, "start": dtime(18, 0), "end": dtime(19, 0)}])
    assert _segment_is_open(EQ, _at(day, 18, 30))
    assert not _segment_is_open(EQ, _at(day, 10, 0))


def test_other_dates_keep_the_calendar(schedule):
    schedule(NSE=NSE_SPECIAL)
    assert _segment_is_open(EQ, _at(date(2026, 11, 2), 10, 0))
    assert not _segment_is_open(EQ, _at(date(2026, 11, 2), 20, 0))
    assert not _segment_is_open(EQ, _at(date(2026, 11, 1), 10, 0))  # plain Sunday


def test_special_session_day_is_a_trading_day(schedule):
    assert not is_trading_day(MUHURAT, {MUHURAT}, exchange="NSE")
    schedule(NSE=NSE_SPECIAL)
    assert is_trading_day(MUHURAT, {MUHURAT}, exchange="NSE")
