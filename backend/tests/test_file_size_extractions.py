"""The file-size-ratchet extractions are pure moves: the original modules keep
exporting the same objects, and the moved helpers behave identically."""
from __future__ import annotations

import importlib

import pytest

_MOVES = [
    ("backend.api.routes.hedge_proxies", "backend.api.routes.hedge_proxy_math", ["_beta_r2_sigmas_from_returns"]),
    ("backend.api.routes.orders", "backend.api.routes.orders_paper_row", ["_chase_process_paper_row"]),
    ("backend.api.routes.positions", "backend.api.routes.positions_symbol_utils", ["_option_type"]),
    ("backend.api.routes.strategies", "backend.api.routes.strategies_ltp",
     ["_strat_fill_from_ticker", "_strat_fill_from_broker", "_fetch_ltp_map_for_symbols"]),
    ("backend.brokers.broker_apis", "backend.brokers.lkg_keys", ["_lkg_key", "_lkg_lookup"]),
    ("backend.brokers.connections", "backend.brokers.conn_event_shim", ["_emit_conn_event"]),
    ("backend.brokers.kite_ticker", "backend.brokers.conn_event_shim", ["_emit_conn_event"]),
]


@pytest.mark.parametrize("orig,new,names", _MOVES)
def test_moved_names_are_same_objects(orig, new, names):
    o, n = importlib.import_module(orig), importlib.import_module(new)
    for name in names:
        # __module__ (not `is`): robust to other tests that reload a module.
        assert getattr(o, name).__module__ == new


def test_option_type_requires_strike_digit():
    from backend.api.routes.positions_symbol_utils import _option_type
    assert _option_type("NIFTY24800CE") == "CE"
    assert _option_type("NIFTY24800PE") == "PE"
    assert _option_type("RELIANCE") is None
    assert _option_type("BANKNIFTY24AUGFUT") is None


def test_paper_row_helper_semantics():
    from types import SimpleNamespace
    from backend.api.routes.orders_paper_row import _chase_process_paper_row
    r = SimpleNamespace(id=1, status="OPEN", detail="")
    assert _chase_process_paper_row(r, {1}) == (False, 0)
    assert _chase_process_paper_row(r, set(), dry_run=True) == (True, 1) and r.status == "OPEN"
    assert _chase_process_paper_row(r, set()) == (True, 1) and r.status == "UNFILLED"
    r2 = SimpleNamespace(id=2, status="COMPLETE", detail="")
    assert _chase_process_paper_row(r2, set()) == (True, 0)


def test_lkg_key_and_lookup():
    from backend.brokers.lkg_keys import _lkg_key, _lkg_lookup
    assert _lkg_key("crude", "mcx") == "MCX:crude"
    assert _lkg_key("nse:INFY") == "NSE:INFY"
    assert _lkg_key("") == ""
    cache = {"INFY": 1, "MCX:GOLD": 2}
    assert _lkg_lookup(cache, "INFY", "NSE") == 1      # scoped miss -> bare fallback
    assert _lkg_lookup(cache, "GOLD", None) == 2       # unscoped read finds the exchange entry
    assert _lkg_lookup(cache, "NOPE", "NSE") is None
