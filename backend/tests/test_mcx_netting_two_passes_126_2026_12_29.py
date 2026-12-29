"""#126 characterisation: the two MCX netting passes side by side.

`compute_mcx_ce_pe_net_groups` (feeds the `is_unhedged` / `net_qty` agent
columns) sums signed CE/PE quantity per (root, expiry). The close plan's
classifier (`classify_from_context` -> `ExpiryEngine.classify_prepared`)
pairs legs per account and adds futures offsets. These tests PIN that the two
disagree on ordinary books; they change nothing. Which meaning the columns
should have is an open decision on #126.
"""
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo.expiry import classify_from_context
from backend.api.algo.grammar_tokens.scope_positions_expiring_today_mcx_unhedged import (
    compute_mcx_ce_pe_net_groups,
)

NOW = datetime(2026, 12, 29, 21, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
SPOT = {"GOLDM": 130000.0}


def _leg(symbol, qty, account="ZZ0000"):
    return {"exchange": "MCX", "tradingsymbol": symbol, "quantity": qty,
            "account": account, "product": "NRML"}


CE_LOW, CE_HIGH = "GOLDM26DEC120000CE", "GOLDM26DEC125000CE"
PE_HIGH, PE_LOW = "GOLDM26DEC140000PE", "GOLDM26DEC120000PE"
FUT = "GOLDM27JANFUT"


def _both(rows):
    """(crude "unhedged" per symbol+account, {symbol+account} the close
    classifier says still need closing)."""
    crude = {}
    for group in compute_mcx_ce_pe_net_groups(rows).values():
        for r in group["rows"]:
            crude[(r["account"], r["tradingsymbol"])] = group["net_qty"] != 0
    legs = classify_from_context(rows, rows, SPOT, exchange_filter="MCX", now=NOW)
    return crude, {(p.account, p.tradingsymbol) for p in legs if p.needs_close}


@pytest.mark.parametrize("rows, unhedged, to_close", [
    # long CE + short PE, both ITM: sum says hedged, engine closes both
    ([_leg(CE_LOW, 10), _leg(PE_HIGH, -10)], False, 2),
    # long ITM call + long ITM put: sum says unhedged, engine pairs them
    ([_leg(CE_LOW, 10), _leg(PE_HIGH, 10)], True, 0),
    # call spread split over two accounts: sum nets across accounts
    ([_leg(CE_LOW, 10), _leg(CE_HIGH, -10, "ZZ1111")], False, 2),
], ids=["synthetic", "guts", "two-accounts"])
def test_the_two_passes_disagree(rows, unhedged, to_close):
    crude, close = _both(rows)
    assert set(crude.values()) == {unhedged}
    assert len(close) == to_close


def test_future_offset_is_invisible_to_the_sum():
    rows = [_leg(CE_LOW, 10), _leg(FUT, -10)]
    with patch("backend.api.algo.expiry._future_matches_option_devolvement",
               return_value=True):
        crude, close = _both(rows)
    assert crude[("ZZ0000", CE_LOW)] is True and close == set()


def test_they_agree_on_a_plain_one_account_spread():
    crude, close = _both([_leg(CE_LOW, 10), _leg(CE_HIGH, -10)])
    assert set(crude.values()) == {False} and close == set()
