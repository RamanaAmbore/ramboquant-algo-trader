"""Facade-split guard: every name moved out of orders_place is re-exported as the same object."""
import importlib
import pytest

FACADE = "backend.api.routes.orders_place"
MOVED = {
    "backend.api.routes.orders_place_validate": ['_validate_ticket_mode', '_opl_check_enum_field', '_opl_check_price_requirements', '_validate_ticket_enums', '_ticket_validate_account', '_accounts_disallowed_for_trader', '_trader_account_scope_error', '_ticket_closed_market_detail', '_opl_preflight_log_suffix', '_ticket_check_mcx_size_cap', '_opl_chase_eligible', '_opp_paper_write_placed_event', '_opp_paper_record_manual_event', '_opp_shadow_write_placed_event', '_ticket_reject_non_live_on_prod'],
    "backend.api.routes.orders_place_persist": ['_ticket_record_preflight_block', '_opl_send_failure_alert', '_opl_record_manual_failure', '_opp_paper_persist_row', '_opp_paper_register_chase', '_opp_shadow_persist_row'],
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
