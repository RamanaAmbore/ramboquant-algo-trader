"""#72: an unknown F&O lot size is 0, never 1 (a lot size of 1 makes lots equal quantity)."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.api.algo.actions_preflight import _preflight_check_qty_freeze
from backend.api.algo.daily_snapshot import snapshot_daily_book
from backend.api.algo.daily_snapshot_rows import _positions_qty_fields
from backend.api.routes.instruments import _build_instrument_row
from backend.api.routes.options_chain_helpers import _chain_quotes_build_sym_map


def test_snapshot_cold_index_stores_unknown_not_lots_equal_to_qty():
    out = _positions_qty_fields({"quantity": 150}, "NFO", "NIFTY25APRFUT", {})
    assert (out[0], out[1], out[2]) == (150, 0, 0)


def test_snapshot_known_and_equity_unchanged():
    idx = {("NFO", "NIFTY25APRFUT"): 75}
    assert _positions_qty_fields({"quantity": -150}, "NFO", "NIFTY25APRFUT", idx)[1:3] == (-2, 75)
    assert _positions_qty_fields({"quantity": 10}, "NSE", "SBIN", {})[1:3] == (10, 1)
    mcx = _positions_qty_fields({"quantity": 2, "multiplier": 100}, "MCX", "CRUDEOIL25APRFUT", {})
    assert mcx[:3] == (200, 2, 100)


def _inst(exch, **kw):
    return {"tradingsymbol": "X", "exchange": exch, "instrument_type": "FUT", **kw}


def test_instrument_row_missing_lot_size():
    assert _build_instrument_row(_inst("NFO"), "NFO", set()).ls == 0
    assert _build_instrument_row(_inst("NSE"), "NSE", set()).ls == 1
    assert _build_instrument_row(_inst("NFO", lot_size=75), "NFO", set()).ls == 75


def test_freeze_message_gives_no_lot_count_when_unknown():
    unknown = _preflight_check_qty_freeze([{"tradingsymbol": "X", "freeze_qty": 1800}], "X", 3600)
    assert "lot" not in unknown["fix"] and "1,800" in unknown["fix"]
    known = _preflight_check_qty_freeze(
        [{"tradingsymbol": "X", "freeze_qty": 1800, "lot_size": 75}], "X", 3600)
    assert "(24 lots)" in known["fix"]


def test_chain_symbol_map_does_not_turn_unknown_into_one():
    inst = SimpleNamespace(t="CE", s="NIFTY99APR100CE", x="2999-04-01", k=100.0, ls=0, e="NFO")
    by_strike, _ = _chain_quotes_build_sym_map(SimpleNamespace(items=[inst]), "NIFTY", "2999-04-01")
    assert by_strike[100.0]["CE"]["ls"] == 0


@pytest.mark.asyncio
async def test_snapshot_warms_the_lot_index_first():
    class Warmed(Exception):
        pass

    conn = SimpleNamespace(conn={"TEST001": object()})
    with patch("backend.api.algo.daily_snapshot._get_connections", return_value=conn), \
         patch("backend.brokers.adapters.kite.ensure_lot_index", side_effect=Warmed) as warm, \
         pytest.raises(Warmed):
        await snapshot_daily_book()
    warm.assert_awaited_once()
