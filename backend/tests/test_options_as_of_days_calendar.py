"""0 DTE parity of the what-if (`as_of_days`) curve for a two-expiry book:
slider 0 means "at the NEAR expiry", so far legs keep their remaining time,
exactly as the expiry curve prices them."""

from __future__ import annotations

import pytest

import backend.api.routes.options as _options_mod
from backend.api.routes.options import _strategy_compute_curves


@pytest.mark.parametrize("is_mcx", [False, True])
def test_as_of_zero_matches_expiry_curve_for_calendar_book(is_mcx):
    near, far = 14 / 365.0, 45 / 365.0
    legs = [
        {"kind": "fut", "strike": 0.0, "opt_type": "", "qty": 10,
         "entry_price": 24400.0, "T_years": 0.0, "sigma": 0.16},
        {"kind": "opt", "strike": 24500, "opt_type": "CE", "qty": -50,
         "entry_price": 120.0, "T_years": near, "sigma": 0.16, "is_mcx": is_mcx},
        {"kind": "opt", "strike": 24700, "opt_type": "PE", "qty": 50,
         "entry_price": 260.0, "T_years": far, "sigma": 0.18, "is_mcx": is_mcx},
    ]
    with _options_mod._LEG_CURVE_CACHE_LOCK:
        _options_mod._LEG_CURVE_CACHE.clear()
    curve, *_ = _strategy_compute_curves(
        legs, 24600.0, 0.1, 21, 0, near, 2.5,
        as_of_days=0, current_dte_days=near * 365.0,
    )
    assert curve
    for pt in curve:
        assert pt["today_value"] == pytest.approx(pt["expiry_value"], abs=0.02)


@pytest.mark.parametrize("as_of", [0.0, 0.1, 0.25])
def test_fractional_days_on_expiry_day(as_of):
    """6h left: a fraction of a day reprices between expiry (0) and today (all of it)."""
    left = 0.25
    legs = [{"kind": "opt", "strike": 24500, "opt_type": "CE", "qty": -50,
             "entry_price": 120.0, "T_years": left / 365.0, "sigma": 0.3}]
    with _options_mod._LEG_CURVE_CACHE_LOCK:
        _options_mod._LEG_CURVE_CACHE.clear()
    args = (legs, 24500.0, 0.05, 11, 0, left / 365.0, 2.5)
    base, *_ = _strategy_compute_curves(*args, as_of_days=None, current_dte_days=left)
    base_today = base[5]["today_value"]
    what_if, *_ = _strategy_compute_curves(*args, as_of_days=as_of, current_dte_days=left)
    mid = what_if[5]  # at the money: all time value
    if as_of == 0.0:
        assert mid["today_value"] == mid["expiry_value"]
    elif as_of == left:
        assert mid["today_value"] == pytest.approx(base_today, abs=0.02)
    else:
        assert base_today < mid["today_value"] < mid["expiry_value"]
