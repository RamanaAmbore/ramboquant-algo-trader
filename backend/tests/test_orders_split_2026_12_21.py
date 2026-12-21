"""Facade-split guard: every name moved out of orders is re-exported as the same object."""
import importlib
import pytest

FACADE = "backend.api.routes.orders"
MOVED = {
    "backend.api.routes.orders_parse": ['_MCX_LOTS_CONVENTION_BROKERS', '_mcx_postback_qty_to_contracts', '_PB_RAW_PAYLOAD_SENSITIVE_KEYS', '_pb_redact_payload_for_log', '_rco_parse_dhan_postback_body', '_rco_parse_groww_postback_body', '_rco_parse_preflight_identity', '_rco_parse_preflight_scalars', '_rco_parse_preflight_body', '_rco_validate_preflight_params', '_GROWW_EXCHANGE_TO_KITE', '_groww_parse_payload'],
    "backend.api.routes.orders_rows": ['_rco_mark_no_id_rejected', '_rco_mark_paper_dropped', '_chase_row_superseded_ids', '_fetch_agent_name_map', '_chase_row_to_info', '_draft_validate_input'],
    "backend.api.routes.orders_kill": ['_rco_apply_kill_status', '_KILL_RETRYABLE_STATUSES', '_rco_kill_already_terminal_response', '_rco_kill_predates_current_session', '_rco_kill_force_resolve_stale', '_RCO_KILL_GONE_HINTS', '_rco_kill_error_looks_gone'],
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
