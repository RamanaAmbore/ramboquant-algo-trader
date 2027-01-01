"""#110 (#126): the `is_unhedged` / `net_qty` agent columns read the ONE MCX
netting, the close path's (`classify_from_context` ->
`ExpiryEngine.classify_prepared`).

They used to come from a second pass that summed signed CE/PE quantity per
(root, expiry). The books below are the ones the two disagreed on; each now
asserts the close path's answer (old sum answer noted per case).
"""
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo.expiry import classify_from_context
from backend.api.background_tasks.perf_refresh import _broadcast_mcx_ce_pe_group_columns

NOW = datetime(2026, 12, 29, 21, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
SPOT = {"GOLDM": 130000.0}


def _leg(symbol, qty, account="ZZ0000", product="NRML"):
    return {"exchange": "MCX", "tradingsymbol": symbol, "quantity": qty,
            "account": account, "product": product}


CE_LOW, CE_HIGH = "GOLDM26DEC120000CE", "GOLDM26DEC125000CE"
PE_HIGH, CE_OTM = "GOLDM26DEC140000PE", "GOLDM26DEC150000CE"
FUT = "GOLDM27JANFUT"


def _cols(rows, spot=SPOT):
    _broadcast_mcx_ce_pe_group_columns(rows, spot, NOW)
    return [(r["is_unhedged"], r["net_qty"]) for r in rows]


def _close_path(rows):
    legs = classify_from_context(rows, rows, SPOT, exchange_filter="MCX", now=NOW)
    return {(p.account, p.tradingsymbol): (1.0 if p.needs_close else 0.0, p.residual_qty)
            for p in legs}


@pytest.mark.parametrize("rows, expected", [
    # long CE + short PE, both ITM (sum: hedged) -> both to close
    ([_leg(CE_LOW, 10), _leg(PE_HIGH, -10)], [(1.0, 10), (1.0, -10)]),
    # long ITM call + long ITM put (sum: unhedged) -> the engine pairs them
    ([_leg(CE_LOW, 10), _leg(PE_HIGH, 10)], [(0.0, 0), (0.0, 0)]),
    # spread split over two accounts (sum: netted across accounts) -> both to close
    ([_leg(CE_LOW, 10), _leg(CE_HIGH, -10, "ZZ1111")], [(1.0, 10), (1.0, -10)]),
    # plain one-account spread: both passes always agreed
    ([_leg(CE_LOW, 10), _leg(CE_HIGH, -10)], [(0.0, 0), (0.0, 0)]),
    # lone OTM leg (sum: unhedged) -> the close path closes nothing
    ([_leg(CE_OTM, 10)], [(0.0, 10)]),
    # partial hedge: the residual sits on the leg that keeps it
    ([_leg(CE_LOW, 20), _leg(CE_HIGH, -10)], [(1.0, 10), (0.0, 0)]),
], ids=["synthetic", "guts", "two-accounts", "spread", "otm", "partial"])
def test_columns_are_the_close_paths_answer(rows, expected):
    assert _cols(rows) == expected
    assert _close_path(rows) == {(r["account"], r["tradingsymbol"]): e
                                 for r, e in zip(rows, expected)}


def test_a_future_offsets_the_option_and_gets_no_value_itself():
    rows = [_leg(CE_LOW, 10), _leg(FUT, -10)]
    with patch("backend.api.algo.expiry._future_matches_option_devolvement",
               return_value=True):
        assert _cols(rows) == [(0.0, 0), (None, None)]


def test_unknown_moneyness_reads_unhedged_like_the_scope_token():
    assert _cols([_leg(CE_LOW, 10), _leg(CE_HIGH, -10)], spot={}) == [(1.0, 10), (1.0, -10)]


def test_one_symbol_under_two_products_keeps_a_value_per_row():
    rows = [_leg(CE_LOW, 10), _leg(CE_LOW, -4, product="MIS")]
    assert _cols(rows) == [(1.0, 6), (0.0, 0)]


def test_non_mcx_unreadable_and_failed_classification_stay_none():
    nfo = {"exchange": "NFO", "tradingsymbol": "NIFTY26DEC22000CE", "quantity": 50}
    rows = [nfo, _leg(CE_LOW, "not-a-number"), _leg("NOT_A_SYMBOL", 1)]
    assert _cols(rows) == [(None, None)] * 3
    rows = [_leg(CE_LOW, 10)]
    with patch("backend.api.algo.expiry.classify_from_context", side_effect=RuntimeError("x")):
        assert _cols(rows) == [(None, None)]


def test_columns_are_set_after_spot_prices_and_instruments_are_ready():
    import inspect

    from backend.api.background_tasks import perf_refresh
    src = inspect.getsource(perf_refresh._perf_run_agent_engine)
    call = src.index("_broadcast_mcx_ce_pe_group_columns(position_rows, spot_prices, now)")
    assert src.index("_resolve_spot_prices") < call
    assert src.index("await warm_instruments_on_miss") < call < src.index("await run_cycle")
