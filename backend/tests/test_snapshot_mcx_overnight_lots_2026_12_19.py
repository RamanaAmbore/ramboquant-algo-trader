"""2026-12-18 MCX close: post-close Day P&L of every MCX row came out ~lot_size
times too small on the price-move term (firm Day P&L +7L live -> negative after
close). Cause: `payload_json` keeps Kite's raw row, whose MCX quantity fields are
in LOTS (overnight_quantity -2), while `daily_book.qty`/avg/total_pnl are in
CONTRACTS (-200). Fixed in positions_helpers.build_row_from_snapshot_raw via
`_payload_qty_unit_factor`. Rows below are the real prod 2026-12-18 values."""
import json
from datetime import datetime, timezone

import pytest

from backend.api.routes.positions_helpers import (
    _payload_qty_unit_factor, build_row_from_snapshot_raw,
)


def _row(symbol, exch, qty, avg, ltp, day_pnl, total, pc, payload, psp=None, lot_size=None, extra=()):
    base = (
        "ACCT", symbol, exch, qty, avg, ltp, day_pnl, total, json.dumps(payload),
        datetime(2026, 12, 18, 18, 41, tzinfo=timezone.utc), pc, None, psp, None,
    )
    return base + tuple(extra) + ((None, None, lot_size) if lot_size is not None and not extra else ())


GOLD_FEB = dict(symbol="GOLD27FEBFUT", exch="MCX", qty=-200, avg=124921.0, ltp=125800.0,
                day_pnl=254600.0, total=-175800.0, pc=127073.0)


def test_mcx_future_day_pnl_matches_kite_m2m_when_payload_is_in_lots():
    payload = {"quantity": -2, "overnight_quantity": -2, "day_buy_quantity": 0, "day_sell_quantity": 0}
    r = build_row_from_snapshot_raw(_row(payload=payload, psp=-441000.0, **GOLD_FEB))
    assert r.day_change_val == pytest.approx(254600.0)          # (125800-127073) * -200
    assert r.prev_settlement_pnl == pytest.approx(-175800.0 - 254600.0)
    assert r.overnight_quantity == -200                          # contracts, same unit as quantity


def test_old_lot_misread_is_gone():
    payload = {"quantity": -2, "overnight_quantity": -2}
    r = build_row_from_snapshot_raw(_row(payload=payload, **GOLD_FEB))
    assert abs(r.day_change_val - (-171496.0)) > 1000            # the buggy value


def test_goldm_long_and_partial_overnight_in_lots():
    # GOLDM27JANFUT +80 (8 lots of 10): day = (124905-126178) * 80
    p = {"quantity": 8, "overnight_quantity": 8}
    r = build_row_from_snapshot_raw(_row("GOLDM27JANFUT", "MCX", 80, 129139.75, 124905.0, -101840.0,
                                         -338780.0, 126178.0, p))
    assert r.day_change_val == pytest.approx(-101840.0)
    # option row opened as 3 lots overnight, 2 left (bought 1 back): oq*(lots->contracts)=300
    p2 = {"quantity": -2, "overnight_quantity": -3, "day_buy_quantity": 1}
    f = _payload_qty_unit_factor("MCX", -200, json.dumps(p2), 100)
    assert f == 100.0


def test_nse_rows_are_untouched():
    p = {"quantity": 75, "overnight_quantity": 75}
    assert _payload_qty_unit_factor("NFO", 75, json.dumps(p), 75) == 1.0
    assert _payload_qty_unit_factor("NSE", 10, json.dumps({"quantity": 10}), None) == 1.0


def test_closed_mcx_row_uses_lot_size_when_payload_quantity_is_zero():
    p = {"quantity": 0, "overnight_quantity": -2}
    assert _payload_qty_unit_factor("MCX", 0, json.dumps(p), 100) == 100.0
    assert _payload_qty_unit_factor("MCX", 0, json.dumps(p), None) == 1.0   # unknown unit: old behaviour


def test_payload_already_in_contracts_is_not_scaled():
    p = {"quantity": -200, "overnight_quantity": -200}
    assert _payload_qty_unit_factor("MCX", -200, json.dumps(p), 100) == 1.0


def test_non_integer_ratio_is_ambiguous_and_left_alone():
    p = {"quantity": -3, "overnight_quantity": -3}
    assert _payload_qty_unit_factor("MCX", -200, json.dumps(p), 100) == 1.0


def test_lot_size_column_threaded_from_tuple_index_16():
    p = {"quantity": 0, "overnight_quantity": -2}
    row = _row("GOLD27FEBFUT", "MCX", 0, 124921.0, 125800.0, 254600.0, 254600.0, 127073.0, p,
               extra=(None, None, 100))
    r = build_row_from_snapshot_raw(row)
    assert r.overnight_quantity == -200
