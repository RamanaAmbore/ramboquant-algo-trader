"""Facade/identity guard for the quote split (2026-12-21)."""
import importlib
import subprocess
import sys

import pytest

import backend.api.routes.quote as facade

MOVED = {
 "quote_schemas": [
  "BatchQuoteRequest",
  "BatchQuoteResponse",
  "BatchQuoteRow",
  "DepthLevel",
  "QuoteResponse",
  "SparklineRequest",
  "SparklineResponse",
  "SparklineSymbol"
 ],
 "quote_helpers": [
  "_build_live_batch_row",
  "_build_lkg_payload_from_quote",
  "_exchange_walk_order",
  "_exchanges_from_keys",
  "_extract_bid_ask",
  "_extract_top_price",
  "_normalize_batch_keys",
  "_parse_depth_levels",
  "_persist_one_closed_hours_quote",
  "_qt_broker_token_map",
  "_qt_build_lkg_row",
  "_qt_fetch_full_quote",
  "_qt_is_dead_live_quote",
  "_qt_is_seg_open",
  "_qt_live_change",
  "_qt_lkg_ltp_snap",
  "_qt_parse_quote_scalars",
  "_qt_slow_walk_token"
 ],
 "quote_sparkline": [
  "_build_sparkline_candidate_syms",
  "_fill_ltp_from_broker",
  "_qt_apply_db_sparkline_rows",
  "_qt_apply_ltp_val",
  "_qt_build_spark_series",
  "_qt_empty_reason",
  "_qt_heal_daily_one",
  "_qt_heal_intraday_one",
  "_qt_parse_sparkline_payload",
  "_qt_query_daily_book_sparkline",
  "_qt_resolve_cds_sym",
  "_qt_resolve_ltp_val",
  "_qt_resolve_mcx_sym",
  "_qt_run_heal_tasks",
  "_qt_try_start_ticker_deferred",
  "_qt_warm_run_stores",
  "_resolve_sparkline_db_key",
  "_ticker_seed_early",
  "compose_sparkline_series"
 ]
}


def _cases():
    return [(m, n) for m, ns in MOVED.items() for n in ns]


@pytest.mark.parametrize("mod,name", _cases())
def test_facade_reexports_same_object(mod, name):
    new = importlib.import_module(f"backend.api.routes.{mod}")
    assert getattr(facade, name) is getattr(new, name)


@pytest.mark.parametrize("mod", sorted(MOVED))
def test_new_module_does_not_import_facade(mod):
    code = (
        f"import sys, backend.api.routes.{mod}; "
        "assert 'backend.api.routes.quote' not in sys.modules"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
