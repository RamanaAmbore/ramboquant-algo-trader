"""Closed-hours Day P&L = overnight x (ltp - prior settlement LTP) + today's fills."""
import json
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pandas as pd
import pytest

from backend.api.algo.nav_frames import _positions_kite_mtm_from_df
from backend.api.helpers import price_for
from backend.api.routes import positions_session_close as sc
from backend.api.routes.positions_snapshot_rows import build_row_from_snapshot_raw
from backend.api.schemas import PositionRow
from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE


def _raw(*, qty, avg, ltp, total, payload, settle, broker_pc, base=100.0,
         exchange="MCX", lot=10, symbol="GOLDM27JANFUT", kind="positions"):
    return ("A", symbol, exchange, qty, Decimal(str(avg)), Decimal(str(ltp)), Decimal("0"),
            Decimal(str(total)), json.dumps(payload), datetime(2026, 12, 30, 0, 9),
            Decimal(str(broker_pc)), None, Decimal(str(base)), None, kind, qty, lot,
            None if settle is None else Decimal(str(settle)))


def _pj(q, oq, bq=0, bv=0, sq=0, sv=0, mult=10, **kw):
    return {"quantity": q, "overnight_quantity": oq, "day_buy_quantity": bq,
            "day_buy_value": bv, "day_sell_quantity": sq, "day_sell_value": sv,
            "multiplier": mult, "product": "NRML", **kw}


def _nav_day(row):
    """What NavStrip P computes."""
    return row.pnl - row.prev_settlement_pnl


def test_traded_future_uses_settlement_ltp_and_fills():
    row = build_row_from_snapshot_raw(_raw(
        qty=-90, avg=123617, ltp=122953, total=-12710, settle=123882, broker_pc=123800,
        payload=_pj(-9, -14, bq=7, bv=8725660, sq=2, sv=2479330, m2m=19900)))
    assert row.day_change_val == pytest.approx(31380.0)
    assert _nav_day(row) == pytest.approx(31380.0)
    assert row.prev_close == 123882 and row.overnight_quantity == -140
    assert row.m2m == 19900


@pytest.mark.parametrize("qty, oq, bq, bv, sq, sv, expected", [
    (-100, -100, 0, 0, 0, 0, 5000.0),                   # pure carry
    (-150, -100, 0, 0, 50, 47500, 7500.0),              # added to
    (-40, -100, 60, 55800, 0, 0, 3200.0),               # partly closed
    (30, -170, 280, 266000, 80, 76000, -1500.0),        # flipped through zero
    (0, -100, 100, 92000, 0, 0, 3000.0),                # closed
])
def test_split_cases(qty, oq, bq, bv, sq, sv, expected):
    ltp, settle = 900.0, 950.0
    row = build_row_from_snapshot_raw(_raw(
        qty=qty, avg=1000, ltp=ltp, total=1234, settle=settle, broker_pc=700,
        payload=_pj(qty // 10, oq // 10, bq // 10, bv, sq // 10, sv)))
    assert row.day_change_val == pytest.approx(expected)
    assert _nav_day(row) == pytest.approx(expected)


def test_payload_older_than_qty_column_is_not_scaled_by_the_ratio():
    # 2026-12-29: qty -200, preserved payload -1 lot: the ratio 200 gave oq -200.
    row = build_row_from_snapshot_raw(_raw(
        qty=-200, avg=1665, ltp=1150.5, total=102900, settle=2122, broker_pc=2096,
        lot=100, symbol="GOLD26DEC123000CE", payload=_pj(-1, -1, mult=100, m2m=-3100)))
    assert row.overnight_quantity == -100
    assert row.m2m is None


def test_no_prior_row_keeps_the_stored_close():
    row = build_row_from_snapshot_raw(_raw(
        qty=-100, avg=1000, ltp=900, total=10000, settle=None, broker_pc=960,
        payload=_pj(-10, -10)))
    assert row.prev_close == 960 and row.day_change_val == pytest.approx(6000.0)


def test_nse_option_row():
    row = build_row_from_snapshot_raw(_raw(
        qty=75, avg=100, ltp=130, total=2250, settle=120, broker_pc=118, exchange="NFO",
        lot=75, symbol="NIFTY27JAN24000CE", payload=_pj(75, 75, mult=1)))
    assert row.day_change_val == pytest.approx(750.0)


def test_nav_takes_broker_m2m_for_a_carried_future():
    df = pd.DataFrame([{"account": "A", "tradingsymbol": "GOLDM27JANFUT", "quantity": -90,
                        "overnight_quantity": -140, "m2m": 19900.0,
                        "day_change_val": 31380.0, "pnl": -12710.0}])
    assert _positions_kite_mtm_from_df(df)[0] == pytest.approx(19900.0)


@pytest.mark.asyncio
async def test_same_session_batch_keeps_its_previous_close():
    now = datetime(2026, 12, 29, 23, 56, tzinfo=INDIAN_TIMEZONE)
    row = PositionRow(account="A", tradingsymbol="GOLDM27JANFUT", exchange="MCX",
                      product="NRML", quantity=-10, average_price=122000.0, pnl=-500.0,
                      last_price=123000.0, prev_close=123882.0, day_change_val=8820.0)
    view = price_for.View("closed", 122953.0, 123882.0)
    with patch.object(price_for, "views",
                      AsyncMock(return_value={("MCX", "GOLDM27JANFUT"): view})), \
         patch.object(price_for, "phase",
                      AsyncMock(return_value=price_for.Phase("closed", date(2026, 12, 29)))), \
         patch.object(price_for, "clock", lambda: now), \
         patch.object(sc.ps, "close_at", lambda m, d: now.replace(minute=55)):
        out = (await sc.with_session_close(
            [row], {("A", "GOLDM27JANFUT"): now.replace(hour=15)}))[0]
    assert out.prev_close == 123882.0
    assert out.day_change_val == pytest.approx(8820.0 + (122953.0 - 123000.0) * -10)


def test_positions_snapshot_query_reads_the_prior_session_settlement():
    import inspect
    from backend.api.routes import positions
    src = inspect.getsource(positions._positions_snapshot)
    assert "db.captured_at < lb.cutoff_ts" in src and "sb.settle_ltp" in src


@pytest.mark.asyncio
@pytest.mark.parametrize("m2m, expected", [(19900.0, 19900.0), (None, 31380.0)])
async def test_closed_hours_nav_futures_term(m2m, expected):
    from types import SimpleNamespace
    from backend.api.algo.nav_phases import _fetch_positions_from_snapshot
    row = PositionRow(account="A", tradingsymbol="GOLDM27JANFUT", exchange="MCX",
                      product="NRML", quantity=-90, average_price=123617.0, pnl=-12710.0,
                      last_price=122953.0, overnight_quantity=-140,
                      day_change_val=31380.0, m2m=m2m)
    snap = SimpleNamespace(rows=[row], as_of="")
    legs: dict = {}
    with patch("backend.api.routes.positions._positions_snapshot",
               AsyncMock(return_value=snap)), \
         patch("backend.api.algo.nav_write_policy.stale_baseline_error", lambda *a: None):
        await _fetch_positions_from_snapshot([], [], kite_positions_mtm_by_account=legs)
    assert legs["A"] == pytest.approx(expected)


@pytest.mark.parametrize("same_session, m2m, expected", [
    (True, 19900.0, 19900.0 + (122953.0 - 123000.0) * -10),
    (True, None, None),
    (False, 19900.0, None),   # older session's m2m never carries over
])
def test_overlay_never_leaves_a_stale_m2m(same_session, m2m, expected):
    row = PositionRow(account="A", tradingsymbol="GOLDM27JANFUT", exchange="MCX",
                      product="NRML", quantity=-10, average_price=122000.0, pnl=-500.0,
                      last_price=123000.0, prev_close=123882.0, day_change_val=8820.0,
                      m2m=m2m)
    out = sc._at_close(row, 122953.0, same_session)
    assert out.m2m == (None if expected is None else pytest.approx(expected))
