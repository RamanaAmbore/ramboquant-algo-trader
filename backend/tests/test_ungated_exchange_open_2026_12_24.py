"""GAP-29 / GAP-17 (#25 Sprint 3): BCD/NCO (in no gate) and CDS/BCD (09:00-17:00)
get real open/closed answers from their session config."""
import types
from datetime import datetime, time
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.helpers import exchange_clock as ec
from backend.shared import exchanges

_IST = ZoneInfo("Asia/Kolkata")
CFG = {
    "market_segments": {
        "equity": {"holiday_exchange": "NSE", "exchanges": ["NSE", "BSE", "NFO", "BFO", "CDS", "BCD"],
                   "sessions": [{"start": "09:15", "end": "15:30"}]},
        "commodity": {"holiday_exchange": "MCX", "exchanges": ["MCX", "NCO"],
                      "sessions": [{"start": "09:00", "end": "23:30"}],
                      "evening_open_on_holidays": True},
    },
    "currency_hours": {"holiday_exchange": "NSE", "sessions": [{"start": "09:00", "end": "17:00"}]},
}


def _row(gate, exchanges_, close):
    return types.SimpleNamespace(
        gate=gate, date=None, weekdays=[0, 1, 2, 3, 4], open_time=time(8, 0), close_time=close,
        snapshot_time=None, snapshot_reset_time=time(8, 0), exchanges=exchanges_,
        is_open=True, session_name="regular", source="system")


@pytest.fixture
def clock():
    old = ec._CACHE
    ec._CACHE = [_row("NON-MCX", ["NSE", "BSE", "NFO", "BFO", "CDS"], time(15, 30)),
                 _row("MCX", ["MCX"], time(23, 30))]
    yield
    ec._CACHE = old


def _at(h, m=0):  # Wednesday 2026-12-23
    t = datetime(2026, 12, 23, h, m, tzinfo=_IST)
    return patch.object(ec, "_now_ist", lambda: t), t


def _open(ex, h, m=0):
    p, t = _at(h, m)
    with p, patch("backend.shared.helpers.utils.config", CFG), \
         patch("backend.shared.helpers.date_time_utils.timestamp_indian", lambda: t), \
         patch("backend.brokers.broker_apis.fetch_holidays", lambda _e: set()), \
         patch("backend.brokers.broker_apis.fetch_special_sessions", lambda _e: []):
        return ec.is_exchange_open(ex)


def test_cds_open_until_1700_not_1530(clock):
    assert _open("CDS", 16, 0) is True
    assert _open("CDS", 17, 5) is False
    assert _open("CDS", 8, 30) is False
    assert _open("NFO", 16, 0) is False  # equity still closes 15:30


def test_bcd_in_no_gate_is_no_longer_always_open(clock):
    assert _open("BCD", 16, 0) is True
    assert _open("BCD", 18, 0) is False


def test_nco_follows_mcx_session(clock):
    assert _open("NCO", 20, 0) is True
    assert _open("NCO", 23, 58) is False  # winter close 23:55


def test_unknown_exchange_stays_fail_open(clock):
    assert _open("ZZZ", 3, 0) is True


def test_every_registry_exchange_has_an_answer(clock):
    for code in exchanges.ALL_EXCHANGES:
        assert isinstance(_open(code, 10, 0), bool)
