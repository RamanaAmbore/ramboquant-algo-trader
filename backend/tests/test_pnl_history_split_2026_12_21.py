"""Facade/identity guard for the pnl_history split (2026-12-21)."""
import importlib
import subprocess
import sys

import pytest

import backend.api.algo.pnl_history as facade

MOVED = {
 "pnl_history_rows": [
  "_derive_expiry_from_symbol",
  "_fill_fields_for_row",
  "_parse_date_cell",
  "_parse_float_cell",
  "build_dedup_key",
  "build_pnl_derived_sync_row",
  "build_pnl_summary_sync_row",
  "classify_instrument"
 ],
 "pnl_history_dhan": [
  "DhanFifoGroupResult",
  "_DHAN_DERIVATIVE_CUSTOM_SYMBOL_RE",
  "_DHAN_NO_EXPIRY_SENTINEL",
  "_dhan_build_contract_meta",
  "_dhan_contract_expiry",
  "_dhan_default_opening_lot_lookup",
  "_dhan_default_spot_lookup",
  "_dhan_exchange_time",
  "_dhan_fifo_replay_trades",
  "_dhan_group_tradebook_rows",
  "_dhan_instrument_classify",
  "_dhan_option_intrinsic_value",
  "_dhan_security_key",
  "_dhan_settle_group_at_expiry",
  "_dhan_underlying_root",
  "_fetch_dhan_tradebook_rows_raw",
  "_fifo_process_dhan_group",
  "_opposite_sign"
 ],
 "pnl_history_queries": [
  "_pam_aggregate_rows",
  "_pam_all_or_nothing_totals",
  "_pam_build_candidates",
  "_pam_build_segment_net_cells",
  "_pam_filter_combined",
  "_pam_filter_segment_cells",
  "_pam_filter_segment_dict",
  "_pnl_ranked_latest_subquery"
 ]
}


def _cases():
    return [(m, n) for m, ns in MOVED.items() for n in ns]


@pytest.mark.parametrize("mod,name", _cases())
def test_facade_reexports_same_object(mod, name):
    new = importlib.import_module(f"backend.api.algo.{mod}")
    assert getattr(facade, name) is getattr(new, name)


@pytest.mark.parametrize("mod", sorted(MOVED))
def test_new_module_does_not_import_facade(mod):
    code = (
        f"import sys, backend.api.algo.{mod}; "
        "assert 'backend.api.algo.pnl_history' not in sys.modules"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
