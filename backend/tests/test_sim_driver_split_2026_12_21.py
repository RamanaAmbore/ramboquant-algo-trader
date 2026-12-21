"""sim/driver.py split (2026-12-21): the facade re-exports every moved name by identity."""
import importlib

import pytest

from backend.api.algo.sim import driver as facade

_ROWS = (
    "TICK_LOG_LIMIT PRICE_HISTORY_LIMIT MARKET_STATE_PRESETS SimGuardError _resolve_market_state "
    "_recompute_position_row _recompute_holding_row _sd_parse_qty _sd_parse_ltp _sd_resolve_avg "
    "_sd_infer_exchange _sd_parse_custom_row _normalise_custom_positions _sd_qf "
    "_sd_build_watchlist_row _fetch_user_watchlist_rows _UNREALISTIC_DERIV_MOVES "
    "_warn_unrealistic_moves _match_glob _sd_patch_tick_pct _sd_patch_walk_ticks"
).split()


@pytest.mark.parametrize("name", _ROWS)
def test_sim_rows_names_are_facade_identical(name):
    mod = importlib.import_module("backend.api.algo.sim.sim_rows")
    assert getattr(facade, name) is getattr(mod, name)


@pytest.mark.parametrize("modname,cls", [
    ("sim_moves", "SimMovesMixin"),
    ("sim_live_seed", "SimLiveSeedMixin"),
])
def test_mixins_are_driver_bases(modname, cls):
    mod = importlib.import_module(f"backend.api.algo.sim.{modname}")
    assert getattr(facade, cls) is getattr(mod, cls)
    assert getattr(mod, cls) in facade.SimDriver.__mro__


@pytest.mark.parametrize("meth", [
    "_apply_pct", "_apply_moves", "_seed_derivatives", "_revert_settings", "_iter_rows",
    "_sd_fetch_live_frames", "_record_tick", "price_history", "underlying_for",
])
def test_moved_methods_resolve_on_driver(meth):
    assert callable(getattr(facade.SimDriver, meth))


def test_logger_name_unchanged():
    from backend.api.algo.sim import sim_live_seed, sim_moves, sim_rows
    assert sim_rows.logger is facade.logger is sim_moves.logger is sim_live_seed.logger


def test_stays_in_facade():
    for n in ("assert_enabled", "get_scenario", "get_driver", "load_scenarios", "resolved_deploy_branch"):
        assert getattr(facade, n).__module__ != "backend.api.algo.sim.sim_rows" or n == "resolved_deploy_branch"
