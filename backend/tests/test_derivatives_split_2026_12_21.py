"""Facade/identity guard for the derivatives split (2026-12-21)."""
import importlib
import subprocess
import sys

import pytest

import backend.api.algo.derivatives as facade

MOVED = {
 "derivatives_math": [
  "DEFAULT_DTE_DAYS",
  "DEFAULT_IV",
  "DEFAULT_RISK_FREE",
  "SECONDS_PER_YEAR",
  "_AS_A1",
  "_AS_A2",
  "_AS_A3",
  "_AS_A4",
  "_AS_A5",
  "_AS_P",
  "_INV_SQRT_2",
  "_black_76_vec",
  "_black_scholes_vec",
  "_erf_vec",
  "_gbs_d1_d2",
  "_gbs_greeks",
  "_gbs_implied_vol",
  "_gbs_price",
  "_norm_cdf",
  "_norm_cdf_vec",
  "_norm_pdf",
  "prob_above"
 ],
 "derivatives_symbols": [
  "_BSE_UNDERLYINGS",
  "_FUT_MONTHLY",
  "_FUT_MONTH_CODES",
  "_INDEX_LTP_KEY",
  "_MCX_COMMODITIES",
  "_MONTH_BY_CODE_LONG",
  "_MONTH_BY_CODE_SHORT",
  "_NSE_TUESDAY_EXPIRY_EFFECTIVE",
  "_OPT_MONTHLY",
  "_OPT_WEEKLY",
  "_last_friday",
  "_last_thursday",
  "_last_tuesday",
  "_last_weekday",
  "_monthly_expiry",
  "_nse_nfo_equity_monthly_expiry",
  "futures_symbol_for_expiry",
  "is_bse_underlying",
  "is_mcx_underlying",
  "parse_tradingsymbol",
  "underlying_ltp_key"
 ],
 "derivatives_payoff": [
  "_accumulate_leg_slice",
  "_leg_today_expiry_arrays",
  "_slice_fractions",
  "_slice_label",
  "find_breakevens",
  "intermediate_curves",
  "multileg_extremes",
  "multileg_intermediate_curves",
  "multileg_pop",
  "payoff_curve",
  "risk_reward_ratio"
 ],
 "derivatives_lookups": [
  "_ist_today_iso",
  "_matched_or_roll",
  "_next_nse_future",
  "_roll_past_month",
  "lookup_cds_futures_list",
  "lookup_mcx_front_month_future",
  "lookup_mcx_future_for_expiry",
  "lookup_mcx_futures_list"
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
        "assert 'backend.api.algo.derivatives' not in sys.modules"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
