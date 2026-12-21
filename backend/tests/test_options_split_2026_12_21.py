"""options.py split (2026-12-21): the facade must re-export the very objects
defined in the new helper modules (no behaviour change)."""
import importlib
import pytest

import backend.api.routes.options as facade

MOVED = {
    "options_quote_helpers": [
        "_best_depth_price",
        "_depth_mid",
        "_ltp_from_quote",
        "_prev_close_from_quote",
        "_leg_expiry_iso",
        "_ltp_sim_lookup",
        "_ltp_broker_quote",
        "_mcx_fut_candidates",
        "_lookup_mcx_future",
        "_lookup_mcx_same_month",
        "_resolve_position_sim",
        "_resolve_position_live",
        "_resolve_position",
        "_resolve_span_pct",
        "_finite_or_null",
        "_VALID_MODES",
        "_analytics_validate_request",
        "_chain_snapshot_parse_expiry",
    ],
    "options_strategy_helpers": [
        "_leg_curve_cache_key",
        "_strategy_cache_key",
        "_strategy_validate_and_parse",
        "_strategy_anchor_from_modal_expiry",
        "_strategy_pick_spot_anchor",
        "_strategy_option_T_range",
        "_strategy_resolve_as_of_elapsed",
        "_strategy_apply_as_of_days_override",
        "_build_leg_details_list",
        "_strategy_option_expiry_set",
        "_strategy_fetch_bulk_quote",
        "_strategy_collect_leg_metadata",
        "_strategy_build_futures_leg",
        "_strategy_ltp_from_leg_or_quote",
        "_strategy_snapshot_quote_fallback",
    ],
    "options_chain_helpers": [
        "_chain_quotes_build_sym_map",
        "_chain_quotes_build_rows",
        "_CHAIN_QUOTES_MAX_KEYS_PER_CALL",
        "_chain_quotes_quote_chunk",
        "_CHAIN_QUOTES_LAST_PRICE_STALE_MIN",
        "_chain_quotes_last_trade_is_fresh",
        "_chain_quotes_bid_ask_from_q",
        "_chain_quotes_build_book",
        "_chain_quotes_resolve_exchanges",
    ],
}

CASES = [(m, n) for m, names in MOVED.items() for n in names]


@pytest.mark.parametrize("module,name", CASES)
def test_facade_reexports_same_object(module, name):
    mod = importlib.import_module(f"backend.api.routes.{module}")
    assert getattr(facade, name) is getattr(mod, name)


@pytest.mark.parametrize("module", list(MOVED))
def test_new_module_does_not_import_options(module):
    import inspect
    src = inspect.getsource(importlib.import_module(f"backend.api.routes.{module}"))
    assert "routes.options import" not in src
    assert "routes import options" not in src


def test_logger_name_unchanged():
    for module in MOVED:
        mod = importlib.import_module(f"backend.api.routes.{module}")
        lg = getattr(mod, "logger", None)
        if lg is not None:
            assert lg.name == facade.logger.name
