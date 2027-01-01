"""GAP-79 (backend half): /api/market/status carries today's resolved windows."""
import asyncio
from datetime import date, datetime, time
from unittest.mock import patch

from backend.api.helpers import market_status_resolver as msr
from backend.api.helpers import market_status_sessions as ms

EQ = {"holiday_exchange": "NSE", "sessions": [{"start": "09:15", "end": "15:30"}]}


def test_regular_window_from_config():
    assert ms.window_for(EQ, date(2026, 12, 24), []) == {"open": "09:15", "close": "15:30", "special": False}


def test_special_session_replaces_regular_window():
    sp = [{"start": time(14, 20), "end": time(15, 40)}]
    assert ms.window_for(EQ, date(2026, 11, 8), sp) == {"open": "14:20", "close": "15:40", "special": True}


def test_mcx_close_is_dst_resolved():
    co = {"holiday_exchange": "MCX", "sessions": [{"start": "09:00", "end": "23:30"}]}
    # winter date: the YAML 23:30 is replaced by the resolved 23:55
    assert ms.window_for(co, date(2026, 12, 24), [])["close"] == "23:55"


def test_today_session_windows_all_segments_and_failure_isolation():
    real = msr.override

    def fake(day, exchange, trading_open):
        if exchange == "MCX":
            raise RuntimeError("boom")
        return real(day, exchange, trading_open)
    cfg = {"market_segments": {"equity": EQ, "commodity": {"holiday_exchange": "MCX"}},
           "currency_hours": {"holiday_exchange": "NSE", "hours_start": "09:00", "hours_end": "17:00"}}
    with patch("backend.shared.helpers.utils.config", cfg), \
         patch.object(msr, "override", fake):
        out = asyncio.run(ms.today_session_windows(datetime(2026, 12, 24, 10, 0)))
    assert out["nse"]["open"] == "09:15" and out["cds"]["close"] == "17:00" and "mcx" not in out


def test_status_response_field_and_wiring():
    from backend.api.routes.market import MarketStatusResponse
    r = MarketStatusResponse(nse_open=True, mcx_open=False, any_open=True, is_holiday=False,
                             checked_at="x", sessions={"nse": {"open": "09:15"}})
    assert r.sessions["nse"]["open"] == "09:15"
    assert MarketStatusResponse(True, False, True, False, "x").sessions is None
