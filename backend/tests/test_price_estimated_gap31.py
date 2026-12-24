"""GAP-31 (#25, operator 2026-12-24): NSE pre-open shows the live ltp as a
flagged best estimate (`price_estimated`) instead of pinning to prev_close.
prev_close is untouched; MCX 08:00-09:00 and holidays stay pinned."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

IST = ZoneInfo("Asia/Kolkata")


def _cal():
    return (
        patch("backend.brokers.broker_apis.fetch_holidays", side_effect=lambda e: set()),
        patch("backend.brokers.broker_apis.fetch_special_sessions", side_effect=lambda e: []),
    )


def _pos(**kw):
    base = dict(account="A1", tradingsymbol="NIFTY26DEC24000CE", exchange="NFO",
                last_price=105.0, prev_close=100.0, quantity=50, overnight_quantity=50,
                average_price=90.0, realised=0.0, unrealised=750.0, pnl=750.0,
                day_change_val=250.0, day_change=5.0, day_change_percentage=5.0,
                pnl_percentage=16.0)
    base.update(kw)
    return base


def _run_pos(row, hh, mm):
    from backend.api.routes.positions import _resolve_pending_open_exchanges, _pin_pending_open_rows
    df = pd.DataFrame([row])
    now = datetime(2026, 10, 19, hh, mm, tzinfo=IST)
    p1, p2 = _cal()
    with p1, p2, patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now):
        _pin_pending_open_rows(df, _resolve_pending_open_exchanges(df))
    return df


def test_nse_preopen_keeps_live_ltp_flagged():
    df = _run_pos(_pos(), 9, 10)
    assert df.at[0, "last_price"] == pytest.approx(105.0)
    assert df.at[0, "day_change_val"] == pytest.approx(250.0)  # formula unchanged
    assert bool(df.at[0, "price_estimated"]) is True
    assert df.at[0, "prev_close"] == pytest.approx(100.0)


def test_nse_preopen_no_divergence_keeps_pin_and_no_flag():
    df = _run_pos(_pos(last_price=100.0), 9, 10)
    assert df.at[0, "day_change_val"] == pytest.approx(0.0)
    assert "price_estimated" not in df.columns or not bool(df.at[0, "price_estimated"])


def test_nse_preopen_no_live_ltp_keeps_pin():
    df = _run_pos(_pos(last_price=0.0), 9, 10)
    assert df.at[0, "last_price"] == pytest.approx(100.0)
    assert df.at[0, "day_change_val"] == pytest.approx(0.0)
    assert "price_estimated" not in df.columns or not bool(df.at[0, "price_estimated"])


def test_mcx_early_gap_stays_pinned():
    df = _run_pos(_pos(exchange="MCX", tradingsymbol="GOLD26DEC140000CE"), 8, 47)
    assert df.at[0, "last_price"] == pytest.approx(100.0)
    assert "price_estimated" not in df.columns or not bool(df.at[0, "price_estimated"])


def test_before_0900_nse_stays_pinned():
    df = _run_pos(_pos(), 8, 30)
    assert df.at[0, "last_price"] == pytest.approx(100.0)


def test_after_open_untouched_no_flag():
    df = _run_pos(_pos(), 9, 20)
    assert df.at[0, "last_price"] == pytest.approx(105.0)
    assert "price_estimated" not in df.columns


def test_holiday_stays_pinned():
    from datetime import date
    from backend.api.routes.positions import _resolve_pending_open_exchanges, _pin_pending_open_rows
    df = pd.DataFrame([_pos()])
    now = datetime(2026, 10, 19, 9, 10, tzinfo=IST)
    with patch("backend.brokers.broker_apis.fetch_holidays",
               side_effect=lambda e: {date(2026, 10, 19)} if e.upper() == "NSE" else set()), \
         patch("backend.brokers.broker_apis.fetch_special_sessions", side_effect=lambda e: []), \
         patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now):
        _pin_pending_open_rows(df, _resolve_pending_open_exchanges(df))
    assert df.at[0, "last_price"] == pytest.approx(100.0)


def test_holdings_preopen_flagged_and_tag_keeps_live_price():
    from backend.api.routes.holdings import _pin_pending_open_holdings, _apply_pending_open_tag_holdings
    from backend.api.schemas import HoldingRow
    df = pd.DataFrame([dict(account="A1", tradingsymbol="INFY", exchange="NSE", quantity=10,
                            average_price=90.0, last_price=105.0, prev_close=100.0,
                            inv_val=900.0, cur_val=1050.0, pnl=150.0, day_change=5.0,
                            day_change_val=50.0, day_change_percentage=5.0)])
    now = datetime(2026, 10, 19, 9, 10, tzinfo=IST)
    p1, p2 = _cal()
    with p1, p2, patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now):
        _pin_pending_open_holdings(df)
        assert bool(df.at[0, "price_estimated"]) is True
        assert df.at[0, "day_change_val"] == pytest.approx(50.0)
        row = HoldingRow(account="A1", tradingsymbol="INFY", exchange="NSE", quantity=10,
                         opening_quantity=10, average_price=90.0, last_price=105.0,
                         inv_val=900.0, cur_val=1050.0, pnl=150.0, pnl_percentage=0.0,
                         day_change_val=50.0, day_change_percentage=5.0,
                         prev_close=100.0, price_estimated=True)
        out = _apply_pending_open_tag_holdings([row])[0]
    assert out.current_price == pytest.approx(105.0)
    assert out.price_estimated is True and out.price_source == "pending_open"


def test_position_tag_keeps_live_price_for_estimate_and_pins_otherwise():
    from backend.api.routes.positions import _apply_pending_open_tag
    from backend.api.schemas import PositionRow
    mk = lambda est: PositionRow(account="A1", tradingsymbol="X", exchange="NFO", product="NRML",
                                 quantity=1, average_price=1.0, pnl=0.0, last_price=105.0,
                                 prev_close=100.0, price_estimated=est)
    now = datetime(2026, 10, 19, 9, 10, tzinfo=IST)
    p1, p2 = _cal()
    with p1, p2, patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now):
        e, n = _apply_pending_open_tag([mk(True), mk(False)])
    assert e.current_price == pytest.approx(105.0) and e.price_estimated is True
    assert n.current_price == pytest.approx(100.0) and n.price_estimated is False


def test_schema_default_false_additive():
    from backend.api.schemas import PositionRow
    r = PositionRow(account="A", tradingsymbol="X", exchange="NSE", product="CNC",
                    quantity=1, average_price=1.0, pnl=0.0)
    assert r.price_estimated is False
