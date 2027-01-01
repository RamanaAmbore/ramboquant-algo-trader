"""#166: a leg-curve cache entry made at one spot must not serve another spot."""
from backend.api.algo.derivatives import multileg_payoff_curve
from backend.api.routes import options as _options
from backend.api.routes.options import _strategy_compute_curves


def _clear_leg_curve_cache() -> None:
    with _options._LEG_CURVE_CACHE_LOCK:
        _options._LEG_CURVE_CACHE.clear()


def _spread():
    leg = {"kind": "opt", "opt_type": "CE", "entry_price": 100.0, "T_years": 0.05,
           "sigma": 0.2, "scale_ratio": 1.0}
    return [{**leg, "strike": 24500.0, "qty": 50},
            {**leg, "strike": 24800.0, "qty": -50}]


def _compute(spot: float):
    return _strategy_compute_curves(_spread(), spot, 0.10, 21, 2, 0.05, 3.0)


def test_second_spot_equals_an_uncached_compute():
    _clear_leg_curve_cache()
    _compute(24500.0)
    after_hit = _compute(25000.0)
    _clear_leg_curve_cache()
    fresh = _compute(25000.0)
    assert after_hit == fresh
    want = [p["expiry_value"] for p in multileg_payoff_curve(
        _spread(), S=25000.0, span_pct=0.10, points=21, eval_T=0.05)]
    assert [p["expiry_value"] for p in after_hit[0]] == want


def test_same_spot_still_hits():
    _clear_leg_curve_cache()
    first = _compute(24500.0)
    second = _compute(24500.0)
    assert first[1] is second[1]      # slices served from the cache
