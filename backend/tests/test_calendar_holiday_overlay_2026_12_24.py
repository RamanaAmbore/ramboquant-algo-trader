"""GAP-14 / GAP-67 (#25 Sprint 3): the schedule calendar learns market_holidays;
closed-hours loops use a real holiday-feed key for the NON-MCX gate."""
import types
from datetime import date, datetime, time
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.helpers import exchange_clock as ec
from backend.api.helpers import exchange_clock_holidays as ech

_IST = ZoneInfo("Asia/Kolkata")
HOL = date(2026, 12, 25)  # Friday


def _row(gate, exchanges, close, date_=None, open_=time(8, 0)):
    return types.SimpleNamespace(
        gate=gate, date=date_, weekdays=None if date_ else [0, 1, 2, 3, 4],
        open_time=open_, close_time=close, snapshot_time=None,
        snapshot_reset_time=time(8, 0), exchanges=exchanges, is_open=True,
        session_name="regular", source="system")


@pytest.fixture
def clock():
    rows = [_row("NON-MCX", ["NSE", "NFO"], time(15, 30)),
            _row("MCX", ["MCX"], time(23, 30))]
    old = ec._CACHE, ech._HOLIDAYS
    ec._CACHE = rows
    ech.set_holidays({"NSE": {HOL}})
    yield rows
    ec._CACHE, ech._HOLIDAYS = old


def _at(h, m=0, d=HOL):
    return patch.object(ec, "_now_ist", lambda: datetime(d.year, d.month, d.day, h, m, tzinfo=_IST))


def test_feed_holiday_closes_nse_gate(clock):
    with _at(10):
        assert ec.is_exchange_open("NSE") is False
        assert ec.is_exchange_open("MCX") is True  # MCX keeps its own calendar


def test_feed_holiday_suppresses_snapshot_trigger(clock):
    with _at(15, 45):
        assert [r.gate for r in ec.sessions_with_snapshot_time_now()] == []


def test_non_holiday_still_open(clock):
    with _at(10, d=date(2026, 12, 24)):
        assert ec.is_exchange_open("NSE") is True


def test_date_override_beats_feed_holiday(clock):
    clock.append(_row("NON-MCX", ["NSE"], time(19, 0), date_=HOL, open_=time(18, 0)))
    with _at(18, 30):
        assert ec.is_exchange_open("NSE") is True


def test_today_open_time_none_on_holiday(clock):
    with _at(6):
        rows = ec._effective_gate_rows("NON-MCX")
        assert rows[0].open_time is None


def test_get_segments_uses_nse_for_non_mcx_gate(clock):
    from backend.api.background_tasks import market_status as ms
    with _at(10, d=date(2026, 12, 24)):
        segs = {s["name"]: s for s in ms._get_segments()}
    assert segs["NON-MCX"]["holiday_exchange"] == "NSE"
    assert segs["MCX"]["holiday_exchange"] == "MCX"
