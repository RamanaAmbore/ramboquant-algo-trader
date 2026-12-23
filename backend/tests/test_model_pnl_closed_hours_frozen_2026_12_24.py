"""#25 OBS-04(b): after the close, Model P&L (per-row `model_day_pnl`) is
computed at the displayed snapshot's own time, never at wall-clock now, so it
does not decay across midnight / the 08:00 reset while the market is closed.
Market P&L (day_change_val) is continuous across the same instants except for
the intended pre-open pin at/after 08:00."""
from __future__ import annotations

import asyncio
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.api.routes import positions as pos
from backend.api.schemas import PositionRow

IST = ZoneInfo("Asia/Kolkata")
SNAP = datetime(2026, 12, 23, 23, 56, tzinfo=IST)
CLOCKS = [
    datetime(2026, 12, 23, 23, 50, tzinfo=IST),
    datetime(2026, 12, 23, 23, 58, tzinfo=IST),
    datetime(2026, 12, 24, 0, 5, tzinfo=IST),
    datetime(2026, 12, 24, 7, 59, tzinfo=IST),
    datetime(2026, 12, 24, 8, 1, tzinfo=IST),
]


def _rows():
    base = dict(account="TEST001", exchange="MCX", product="NRML",
                average_price=0.0, prev_settlement_pnl=-50.0)
    fut = PositionRow(tradingsymbol="GOLD27FEBFUT", quantity=5, last_price=130500.0,
                      prev_close=130000.0, pnl=-50.0 + 5 * 500.0, **base)
    opt = PositionRow(tradingsymbol="GOLD27FEB130000CE", quantity=-10, last_price=1500.0,
                      prev_close=1400.0, underlying_ltp=130500.0,
                      pnl=-50.0 + -10 * 100.0, **base)
    return [fut, opt]


def _model(now):
    rows = _rows()
    with patch("backend.brokers.broker_apis.fetch_holidays", return_value=set()), patch(
        "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
    ):
        asyncio.run(pos._enrich_model_day_pnl(rows, anchor_ts=SNAP))
    return rows[1].model_day_pnl


def test_model_pnl_frozen_at_snapshot_time_across_clocks():
    vals = [_model(c) for c in CLOCKS]
    assert vals[0] is not None, "fixture must price the option leg"
    assert all(v == pytest.approx(vals[0], abs=1e-6) for v in vals), vals


def _pending(now, open_now):
    df = pd.DataFrame([dict(
        account="A", tradingsymbol="GOLD27FEBFUT", exchange="MCX", last_price=130500.0,
        prev_close=130000.0, quantity=5, overnight_quantity=5, average_price=129000.0,
        realised=0.0, pnl=7500.0, day_change_val=2500.0, day_change=500.0,
        day_change_percentage=0.4, pnl_percentage=1.0)])
    with patch("backend.brokers.broker_apis.fetch_holidays", return_value=set()), patch(
        "backend.brokers.broker_apis.fetch_special_sessions", return_value=[]), patch(
        "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now), patch(
        "backend.shared.helpers.date_time_utils._segment_is_open", return_value=open_now):
        pend = pos._resolve_pending_open_exchanges(df)
        pos._pin_pending_open_rows(df, pend)
    return float(df.at[0, "day_change_val"])


def test_market_pnl_continuous_until_the_08_reset():
    # open at 23:50; closed afterwards; pre-open pin is the intended reset.
    assert _pending(CLOCKS[0], True) == pytest.approx(2500.0)
    for c in CLOCKS[1:4]:
        assert _pending(c, False) == pytest.approx(2500.0), c
    assert _pending(CLOCKS[4], False) == pytest.approx(0.0)
