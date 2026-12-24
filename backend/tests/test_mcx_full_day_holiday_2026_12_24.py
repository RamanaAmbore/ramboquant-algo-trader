"""GAP-14 MCX (#25): a date MCX lists as a FULL-DAY holiday (morning AND evening
closed) closes the MCX gate all day; an NSE-only holiday or a COM-listed date
whose evening session is Open leaves MCX untouched."""
import types
from datetime import date, datetime, time
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.helpers import exchange_clock as ec
from backend.api.helpers import exchange_clock_holidays as ech
from backend.api.helpers import mcx_full_holidays as mfh

_IST = ZoneInfo("Asia/Kolkata")
FULL = date(2026, 12, 25)      # Friday: MCX closed morning + evening
NSE_ONLY = date(2026, 12, 24)  # Thursday: NSE holiday, MCX trades


def _row(gate, exchanges, close):
    return types.SimpleNamespace(
        gate=gate, date=None, weekdays=[0, 1, 2, 3, 4], open_time=time(8, 0),
        close_time=close, snapshot_time=None, snapshot_reset_time=time(8, 0),
        exchanges=exchanges, is_open=True, session_name="regular", source="system")


@pytest.fixture
def clock():
    old = ec._CACHE, ech._HOLIDAYS
    ec._CACHE = [_row("NON-MCX", ["NSE", "NFO"], time(15, 30)), _row("MCX", ["MCX"], time(23, 30))]
    ech.set_holidays({"NSE": {NSE_ONLY}, "MCX_FULL": {FULL}})
    yield
    ec._CACHE, ech._HOLIDAYS = old


def _at(d, h, m=0):
    return patch.object(ec, "_now_ist", lambda: datetime(d.year, d.month, d.day, h, m, tzinfo=_IST))


def test_full_day_mcx_holiday_closes_mcx_all_day(clock):
    for h in (10, 18, 21):
        with _at(FULL, h):
            assert ec.is_exchange_open("MCX") is False


def test_nse_only_holiday_leaves_mcx_evening_untouched(clock):
    with _at(NSE_ONLY, 18):
        assert ec.is_exchange_open("MCX") is True
        assert ec.is_exchange_open("NSE") is False


def test_mcx_evening_open_com_date_not_in_full_set(clock):
    # COM-listed (market_holidays MCX) but evening Open: absent from MCX_FULL
    other = date(2026, 12, 23)
    with _at(other, 18):
        assert ec.is_exchange_open("MCX") is True


def test_parse_full_day_requires_morning_and_evening_closed():
    data = {"COM": [
        {"tradingDate": "25-Dec-2026", "morning_session": "Closed", "evening_session": "Closed"},
        {"tradingDate": "24-Dec-2026", "morning_session": "Closed", "evening_session": "Open"},
        {"tradingDate": "23-Dec-2026", "morning_session": "Open", "evening_session": "Closed"},
    ]}
    assert mfh.parse_full_day_closed(data) == {date(2026, 12, 25)}


def test_parse_malformed_feed_is_none_not_empty():
    assert mfh.parse_full_day_closed(None) is None
    assert mfh.parse_full_day_closed({"COM": []}) is None
    assert mfh.parse_full_day_closed({}) is None


@pytest.mark.asyncio
async def test_refresh_upserts_under_full_day_key():
    got = {}

    async def fake_upsert(exch, dates, source):
        got.update(exch=exch, dates=set(dates), source=source)
        return len(dates)

    feed = {"COM": [{"tradingDate": "25-Dec-2026", "morning_session": "Closed", "evening_session": "Closed"}]}
    with patch("backend.brokers.broker_calendar._fetch_nse_holiday_master_json", return_value=feed), \
         patch("backend.brokers.broker_calendar._upsert_market_holidays_coro", fake_upsert):
        n = await mfh.refresh()
    assert n == 1 and got == {"exch": "MCX_FULL", "dates": {FULL}, "source": "nse_auto"}
