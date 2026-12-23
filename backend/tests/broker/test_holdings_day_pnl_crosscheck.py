"""Holdings day P&L cross-check — offline run of the live cross-check suite.

The cross-check logic and test class live in
backend/tests/live/live_holdings_day_pnl_crosscheck.py, where holdings come
from the real dev server. Here the SAME class runs against canned holdings
whose broker day_change_val equals (last_price - previous_close) x quantity,
plus tests that feed mismatching data to prove the check fails when it should.
"""
from __future__ import annotations

import pytest

from backend.tests.live.live_holdings_day_pnl_crosscheck import (  # noqa: F401  (collected here)
    PER_SYMBOL_TOLERANCE_RUPEES,
    TestHoldingsDayPnlCrossCheck,
    _run_all_accounts_crosscheck,
    _run_crosscheck_for_account,
    crosscheck_results,
)


def _rows(dcv_a=100.0):
    return [
        {"account": "AC0001", "tradingsymbol": "INFY", "quantity": 10,
         "previous_close": 1550.0, "last_price": 1560.0, "day_change_val": dcv_a},
        {"account": "AC0001", "tradingsymbol": "TCS", "quantity": 5,
         "previous_close": 3440.0, "last_price": 3450.0, "day_change_val": 50.0},
        {"account": "AC0002", "tradingsymbol": "ITC", "quantity": 100,
         "previous_close": 412.0, "last_price": 410.0, "day_change_val": -200.0},
        # fully sold holding: excluded from the held set
        {"account": "AC0002", "tradingsymbol": "SBIN", "quantity": 0,
         "previous_close": 800.0, "last_price": 810.0, "day_change_val": 0.0},
    ]


@pytest.fixture(scope="module")
def holdings_data():
    """Canned holdings rows (overrides the live-fetch fixture)."""
    return _rows()


def test_canned_book_passes_for_every_account():
    res = _run_all_accounts_crosscheck(_rows())
    assert res["total_accounts"] == 2 and res["all_passed"], res
    sold = next(a for a in res["accounts"] if a["account"] == "AC0002")
    assert (sold["n_held"], sold["n_sold"]) == (1, 1), sold


def test_per_symbol_mismatch_is_detected():
    res = _run_crosscheck_for_account("AC0001", _rows(dcv_a=100.0 + PER_SYMBOL_TOLERANCE_RUPEES + 20))
    assert not res["passed"]
    assert [m["sym"] for m in res["mismatches"]] == ["INFY"], res["mismatches"]


def test_aggregate_beyond_tolerance_fails_account():
    rows = _rows()
    for r in rows:
        if r["account"] == "AC0002" and r["quantity"]:
            r["day_change_val"] = -400.0  # formula says -200 -> >5% and >Rs5 off
    res = _run_all_accounts_crosscheck(rows)
    assert not res["all_passed"]
    assert [a["account"] for a in res["accounts"] if not a["passed"]] == ["AC0002"]
