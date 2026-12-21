"""Facade/identity guard for the daily_snapshot split (2026-12-21)."""
import importlib
import subprocess
import sys

import pytest

import backend.api.algo.daily_snapshot as facade

MOVED = {
 "daily_snapshot_rows": [
  "_INTRADAY_FIELDS",
  "_closed_position_exit_ltp",
  "_extract_snapshot_extras",
  "_funds_rows",
  "_is_zero_payload_row",
  "_position_previous_close",
  "_positions_build_row",
  "_positions_load_lot_index",
  "_positions_qty_fields",
  "_positions_row_total_pnl",
  "_row_payload_with_extras",
  "_snap_compute_day_pnl",
  "_snap_position_eod_vals",
  "_trades_rows",
  "kite_seg_from_exchange"
 ],
 "daily_snapshot_fetch": [
  "_backfill_build_df",
  "_backfill_market_data_dicts",
  "_backfill_patch_prices",
  "_backfill_recompute_derived",
  "_fetch_account_data",
  "_safe_fetch",
  "_snap_fetch_funds",
  "_snap_patch_single_price_row",
  "_snap_safe_avg_qty"
 ],
 "daily_snapshot_misc": [
  "_snap_all_filtered",
  "_snap_bars_to_points",
  "_snap_broadcast_book_changed"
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
        "assert 'backend.api.algo.daily_snapshot' not in sys.modules"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
