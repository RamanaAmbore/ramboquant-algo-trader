"""Book cross-check — offline run of the live cross-check suite.

The three check classes (holdings / positions / funds consistency) live in
backend/tests/live/live_book_crosscheck.py, where they run against the real
dev server. Here the SAME classes run against canned, internally consistent
book data (fixture `book_data`), so the checks stay in the default suite
without any network. A second group feeds deliberately inconsistent data to
prove the checks actually fail when the book is wrong.
"""
from __future__ import annotations

import copy

import pytest

from backend.tests.live.live_book_crosscheck import (  # noqa: F401  (collected here)
    TestFundsCrossCheck,
    TestHoldingsCrossCheck,
    TestPositionsCrossCheck,
)

_HOLDINGS_ROWS = [
    {"account": "AC0001", "symbol": "INFY", "quantity": 10, "average_price": 1500.0,
     "last_price": 1560.0, "investment_value": 15000.0, "current_value": 15600.0,
     "day_change_val": 100.0},
    {"account": "AC0001", "symbol": "TCS", "quantity": 5, "average_price": 3400.0,
     "last_price": 3450.0, "investment_value": 17000.0, "current_value": 17250.0,
     "day_change_val": 50.0},
    {"account": "AC0002", "symbol": "ITC", "quantity": 100, "average_price": 400.0,
     "last_price": 410.0, "investment_value": 40000.0, "current_value": 41000.0,
     "day_change_val": -200.0},
]
_HOLDINGS_SUMMARY = [
    {"account": "AC0001", "day_change_val": 150.0},
    {"account": "AC0002", "day_change_val": -200.0},
    {"account": "TOTAL", "day_change_val": -50.0},
]
_POSITIONS_ROWS = [
    {"account": "AC0001", "tradingsymbol": "NIFTY25APRFUT", "quantity": 50,
     "average_price": 22400.0, "last_price": 22500.0, "pnl": 5000.0, "day_change_val": 1200.0},
    {"account": "AC0002", "tradingsymbol": "GOLDM26DECFUT", "quantity": -1,
     "average_price": 130000.0, "last_price": 130500.0, "pnl": -500.0, "day_change_val": -500.0},
]
_POSITIONS_SUMMARY = [
    {"account": "AC0001", "day_change_val": 1200.0},
    {"account": "AC0002", "day_change_val": -500.0},
    {"account": "TOTAL", "day_change_val": 700.0},
]
_FUNDS_ROWS = [
    {"account": "AC0001", "cash": 100000.0, "live_cash": 90000.0, "available_cash": 80000.0,
     "avail_margin": 70000.0, "used_margin": 30000.0, "available_funds": 70000.0},
    {"account": "AC0002", "cash": 5000.0, "live_cash": 5000.0, "available_cash": 5000.0,
     "avail_margin": 4000.0, "used_margin": 1000.0, "available_funds": 4000.0},
]


def _canned() -> dict:
    return copy.deepcopy({
        "holdings": {"rows": _HOLDINGS_ROWS, "summary": _HOLDINGS_SUMMARY},
        "positions": {"rows": _POSITIONS_ROWS, "summary": _POSITIONS_SUMMARY},
        "funds": {"rows": _FUNDS_ROWS},
    })


@pytest.fixture(scope="module")
def book_data():
    """Canned, consistent book (overrides the live-fetch fixture)."""
    return _canned()


# ── the checks must bite on inconsistent data ───────────────────────────────

class TestCrossChecksDetectInconsistency:
    def test_holdings_row_vs_summary_mismatch_fails(self):
        data = _canned()
        data["holdings"]["summary"][0]["day_change_val"] = 999.0
        with pytest.raises(AssertionError, match="mismatches"):
            TestHoldingsCrossCheck().test_row_vs_summary_per_account(data)

    def test_holdings_total_mismatch_fails(self):
        data = _canned()
        data["holdings"]["summary"][2]["day_change_val"] = 500.0
        with pytest.raises(AssertionError, match="TOTAL row mismatch"):
            TestHoldingsCrossCheck().test_summary_total_equals_sum_of_accounts(data)

    def test_holdings_inconsistent_investment_value_fails(self):
        data = _canned()
        data["holdings"]["rows"][0]["investment_value"] = 99999.0
        with pytest.raises(AssertionError, match="investment_value inconsistent"):
            TestHoldingsCrossCheck().test_quantity_and_price_consistency(data)

    def test_positions_total_mismatch_fails(self):
        data = _canned()
        data["positions"]["summary"][2]["day_change_val"] = -1.0
        with pytest.raises(AssertionError, match="TOTAL row mismatch"):
            TestPositionsCrossCheck().test_summary_total_equals_sum_of_accounts(data)

    def test_positions_long_in_profit_with_big_loss_fails(self):
        data = _canned()
        data["positions"]["rows"][0]["pnl"] = -5000.0
        with pytest.raises(AssertionError, match="should be positive"):
            TestPositionsCrossCheck().test_pnl_sign_sanity(data)

    def test_funds_negative_cash_and_margin_fail(self):
        data = _canned()
        data["funds"]["rows"][0]["cash"] = -5000.0
        data["funds"]["rows"][1]["used_margin"] = -5000.0
        with pytest.raises(AssertionError, match="cash="):
            TestFundsCrossCheck().test_cash_nonnegative(data)
        with pytest.raises(AssertionError, match="used_margin="):
            TestFundsCrossCheck().test_used_margin_nonnegative(data)
