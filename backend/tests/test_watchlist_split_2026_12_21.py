"""watchlist.py split (2026-12-21): helpers moved verbatim into
watchlist_schemas / watchlist_items / watchlist_quotes /
watchlist_movers_calc; the facade re-exports the identical objects and the
new modules never import the facade."""
import importlib
import inspect

import pytest

import backend.api.routes.watchlist as facade

_MODULES = {
    "backend.api.routes.watchlist_schemas": [
        "WatchlistItemInfo", "WatchlistInfo", "WatchlistFull",
        "CreateWatchlistRequest", "RenameWatchlistRequest", "AddItemRequest",
        "ReorderItemRequest", "WatchlistQuote", "WatchlistQuotes", "MoverRow",
        "MoversResponse", "DEMO_WATCHLIST_ID", "DEMO_WATCHLIST_NAME",
        "_demo_watchlist_items", "_demo_watchlist_items_as_objs",
    ],
    "backend.api.routes.watchlist_items": [
        "_MAX_ITEMS_PER_LIST", "_actor_sub", "_resolve_user_id", "_wl_info",
        "_item_info", "_expand_root_items_to_futures", "_is_designated_role",
        "_add_item_authorize_and_insert", "_add_item_ticker_subscribe",
        "_apply_reorder_fields", "_apply_rename_fields",
    ],
    "backend.api.routes.watchlist_quotes": [
        "_eod_rows_to_map", "_eod_fallback_map", "_batch_broker_quotes",
        "_collect_watchlist_eod_pairs", "_extract_depth_bid_ask",
        "_apply_watchlist_eod_substitution", "_watchlist_quote_ohlc",
        "_resolve_watchlist_quote_prices", "_build_watchlist_quote_row",
    ],
    "backend.api.routes.watchlist_movers_calc": [
        "_combine_movers", "_force_movers_build_key_map",
        "_force_movers_build_rows", "_mcx_pick_nearest_fut",
        "_mcx_classify_inst", "_mcx_scan_instruments", "_build_mcx_universe",
        "_build_nse_universe", "_movers_parse_broker_quote",
        "_movers_prewarm_special_sessions",
    ],
}
_PAIRS = [(m, n) for m, names in _MODULES.items() for n in names]


@pytest.mark.parametrize("mod,name", _PAIRS)
def test_facade_reexports_same_object(mod, name):
    new = importlib.import_module(mod)
    assert getattr(facade, name) is getattr(new, name)


@pytest.mark.parametrize("mod", list(_MODULES))
def test_new_module_does_not_import_facade(mod):
    src = inspect.getsource(importlib.import_module(mod))
    assert "routes.watchlist import" not in src
    assert "routes import watchlist\n" not in src


def test_moved_logic_behaves():
    assert facade._combine_movers(
        {"A": {"last_pct": 2.0}, "B": {"last_pct": -3.0}}, {}, 1,
    ) == {"A": {"last_pct": 2.0}, "B": {"last_pct": -3.0}}
    assert facade._extract_depth_bid_ask({}) == (None, None)
