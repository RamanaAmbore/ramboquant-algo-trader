"""Facade-split guard: every name moved out of actions_live is re-exported as the same object."""
import importlib
import pytest

FACADE = "backend.api.algo.actions_live"
MOVED = {
    "backend.api.algo.actions_live_hedge_helpers": ['_al_hedge_precheck_symbol', '_al_hedge_account_signal', '_al_hedge_account_is_degraded', '_al_hedge_fallback_ctx', '_al_hedge_build_leg_dict', '_al_chase_status_str', '_al_chase_outcome_is_failure', '_al_detect_hedge_pairing_issue'],
    "backend.api.algo.actions_live_helpers": ['_al_modify_build_kwargs', '_al_positions_to_rows', '_al_positions_filter', '_al_parse_failure_row', '_al_expiry_context_shim', '_al_agent_close_hold_message', '_al_resolve_release_timeout_minutes'],
    "backend.api.algo.actions_live_scope": ['_al_accounts_for_trader_role', '_al_accounts_for_trader_user'],
}


@pytest.mark.parametrize("modname", sorted(MOVED))
def test_moved_names_are_same_objects(modname):
    facade = importlib.import_module(FACADE)
    mod = importlib.import_module(modname)
    for name in MOVED[modname]:
        assert getattr(facade, name) is getattr(mod, name), name


@pytest.mark.parametrize("modname", sorted(MOVED))
def test_new_module_does_not_import_facade(modname):
    import inspect
    src = inspect.getsource(importlib.import_module(modname))
    assert "from " + FACADE + " import" not in src
    assert "import " + FACADE not in src
