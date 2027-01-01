"""#84 DRV-27: after an exchange's close the model is re-priced at that close, the
same clock as the market price it is compared with, whatever later time the
batch's `as_of` carries (an MCX evening row)."""
from __future__ import annotations

import asyncio
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.routes import positions as pos
from backend.api.routes.positions_model_pnl import _model_reprice_clock
from backend.api.schemas import PositionRow

IST = ZoneInfo("Asia/Kolkata")


def _at(day: int, h: int, m: int = 0) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=IST)


def _rows():
    base = dict(account="TEST001", exchange="NFO", product="NRML",
                average_price=0.0, prev_settlement_pnl=-50.0)
    fut = PositionRow(tradingsymbol="NIFTY26DECFUT", quantity=75, last_price=24150.0,
                      prev_close=24000.0, pnl=11200.0, **base)
    opt = PositionRow(tradingsymbol="NIFTY26DEC24000CE", quantity=-75, last_price=260.0,
                      prev_close=220.0, underlying_ltp=24150.0, pnl=-3050.0, **base)
    return [fut, opt]


def _model(as_of):
    rows = _rows()
    key = ("NFO", "NIFTY26DECFUT")
    with patch("backend.brokers.broker_apis.fetch_holidays", return_value=set()), patch(
            "backend.api.algo.derivatives.option_underlying_quote_key",
            return_value=":".join(key)):
        asyncio.run(pos._enrich_model_day_pnl(rows, anchor_ts=as_of))
    return rows[1].model_day_pnl


def test_nse_leg_is_not_decayed_to_the_mcx_snapshot_time():
    at_nse = _model(_at(23, 15, 45))
    assert at_nse is not None, "fixture must price the option leg"
    assert _model(_at(23, 23, 45)) == pytest.approx(at_nse, abs=1e-6)
    assert _model(_at(24, 0, 10)) == pytest.approx(at_nse, abs=1e-6)


@pytest.mark.parametrize("now", [_at(23, 11), _at(23, 15, 0)])
def test_clock_is_unchanged_while_the_exchange_is_open(now):
    assert _model_reprice_clock({"root": "NIFTY"}, False, now) == now


def test_mcx_clock_stops_at_the_mcx_close_of_the_session():
    capped = _model_reprice_clock({"root": "GOLD"}, True, _at(24, 0, 10))
    assert capped.date() == _at(23, 0).date()
    assert capped < _at(24, 0, 0)


@pytest.mark.parametrize("expiry, close", [
    (_at(23, 0).date(), (15, 30)),      # expiring index contract: the cash close
    (_at(30, 0).date(), (15, 45)),      # any other day: the F&O close
])
def test_an_expiring_index_option_stops_at_the_cash_close(expiry, close):
    closes = {"NSE": (15, 30), "NFO": (15, 45)}
    p = {"root": "NIFTY", "symbol": "NIFTY26DEC24000CE", "exchange": "NFO", "expiry": expiry}
    with patch("backend.shared.helpers.date_time_utils.close_time_for_exchange",
               lambda e, d: closes[e]), patch(
            "backend.api.algo.grammar._real_expiry_date_for_symbol", return_value=expiry):
        capped = _model_reprice_clock(p, False, _at(23, 23, 45))
    assert (capped.hour, capped.minute) == close
