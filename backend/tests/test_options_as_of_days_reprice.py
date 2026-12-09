"""
test_options_as_of_days_reprice.py — covers the `as_of_days` what-if
days-to-expiry reprice parameter on `/strategy-analytics`
(`backend/api/routes/options.py`), backing the Payoff-chart slider.

`as_of_days` lets a caller ask "what would this basket's Today curve look
like if only N days remained to expiry" by reusing the SAME
`_accumulate_leg_slice()` elapsed-fraction machinery that already powers
`multileg_intermediate_curves()`'s fixed-count time-slice curves — no new
pricing formula. `None` (the default, every pre-existing caller) is a
complete no-op.

Five quality dimensions per feedback_test_dimensions.md:

  1. SSOT — the override reuses `_accumulate_leg_slice()`, the exact
     machinery `multileg_intermediate_curves()` already uses; asserted by
     exact-equality at `as_of_days=0` against the independently-computed
     `expiry_value` column for a single-expiry basket.
  2. Performance — not separately timed here; the as_of_days branch is
     the same O(1)-per-point cost as the pre-existing `eval_T<=0` bypass
     branch it mirrors (already covered by that branch's own perf tests).
  3. Stale code — source-grep confirms `_strategy_compute_curves` still
     references `_lc_hit`/`_leg_curve_cache_get`/`_leg_curve_cache_put`
     (the cache-hit/miss machinery is untouched, not replaced).
  4. Reusable — `_strategy_resolve_as_of_elapsed` / `_strategy_apply_as_of_days_override`
     are pure helpers taking plain dicts/floats, no hidden globals.
  5. Correctness — the four scenarios named in the plan: no-op default,
     mid-range curve sits between today and expiry, `as_of_days=0` exact
     match to the expiry curve, and the leg-curve cache is never poisoned.
"""

from __future__ import annotations

import inspect
import math

import pytest

import backend.api.routes.options as _options_mod
from backend.api.routes.options import (
    StrategyLeg,
    StrategyRequest,
    _strategy_cache_key,
    _strategy_compute_curves,
    _strategy_resolve_as_of_elapsed,
)
from backend.api.algo.derivatives import multileg_payoff_curve


# ── Fixtures ────────────────────────────────────────────────────────────


def _single_long_ce(T_years: float, strike: float = 24500.0, qty: int = 50) -> list[dict]:
    """A single long call — simple fixture for the "between today and
    expiry" monotonicity-agnostic check."""
    return [
        {"kind": "opt", "strike": strike, "opt_type": "CE", "qty": qty,
         "entry_price": 120.0, "T_years": T_years, "sigma": 0.16,
         "scale_ratio": 1.0},
    ]


def _bull_call_legs(T_years: float = 14 / 365.0) -> list[dict]:
    """2-leg bull-call spread, same-expiry (eval_T == T_years for both
    legs), matching the shared fixture convention used by the other
    leg-curve-cache test files."""
    q = 50
    return [
        {"kind": "opt", "strike": 24500, "opt_type": "CE", "qty":  q,
         "entry_price": 120.0, "T_years": T_years, "sigma": 0.16,
         "scale_ratio": 1.0},
        {"kind": "opt", "strike": 24700, "opt_type": "CE", "qty": -q,
         "entry_price":  35.0, "T_years": T_years, "sigma": 0.18,
         "scale_ratio": 1.0},
    ]


def _clear_leg_curve_cache() -> None:
    with _options_mod._LEG_CURVE_CACHE_LOCK:
        _options_mod._LEG_CURVE_CACHE.clear()


SPAN, PTS, N_SLICES, SPAN_SIGMAS = 0.10, 51, 0, 3.0
S = 24500.0


# ── 1. Pure helper — _strategy_resolve_as_of_elapsed ───────────────────


def test_elapsed_zero_days_remaining_is_full_decay():
    """as_of_days=0, with real DTE left → elapsed=1.0 (full decay, same
    convention as eval_T<=0's own at/past-expiry collapse)."""
    assert _strategy_resolve_as_of_elapsed(0.0, 14.0) == 1.0


def test_elapsed_full_dte_remaining_is_no_decay():
    """as_of_days == current_dte_days (slider at its own default/max) →
    elapsed=0.0 — no decay at all, i.e. today's real curve."""
    assert _strategy_resolve_as_of_elapsed(14.0, 14.0) == 0.0


def test_elapsed_halfway():
    assert _strategy_resolve_as_of_elapsed(7.0, 14.0) == pytest.approx(0.5)


def test_elapsed_clamps_negative_as_of_days_to_zero_remaining():
    """A negative as_of_days (shouldn't happen via the UI's min=0 slider,
    but defended) clamps to 0 days remaining → elapsed=1.0."""
    assert _strategy_resolve_as_of_elapsed(-5.0, 14.0) == 1.0


def test_elapsed_clamps_as_of_days_above_current_dte():
    """Requesting MORE days remaining than the basket's real current DTE
    clamps to current_dte_days → elapsed=0.0 (never negative decay)."""
    assert _strategy_resolve_as_of_elapsed(99.0, 14.0) == 0.0


def test_elapsed_current_dte_zero_or_negative_forces_full_decay():
    """Already at/past the near-leg's own expiry — no "days remaining"
    left to fit a reprice to, so elapsed is forced to 1 regardless of
    the requested as_of_days value."""
    assert _strategy_resolve_as_of_elapsed(5.0, 0.0) == 1.0
    assert _strategy_resolve_as_of_elapsed(0.0, -1.0) == 1.0


def test_elapsed_non_finite_as_of_days_degrades_to_full_decay():
    """A non-finite as_of_days (not reachable via a real JSON request,
    defended anyway) must never propagate NaN into the curve."""
    assert _strategy_resolve_as_of_elapsed(float("nan"), 14.0) == 1.0
    assert _strategy_resolve_as_of_elapsed(float("inf"), 14.0) == 1.0


# ── 2. StrategyRequest field — default + round-trip ────────────────────


def test_as_of_days_defaults_to_none():
    req = StrategyRequest(legs=[StrategyLeg(symbol="NIFTY26JUL24500CE", qty=50, ltp=100.0)])
    assert req.as_of_days is None


def test_as_of_days_accepts_explicit_value():
    req = StrategyRequest(
        legs=[StrategyLeg(symbol="NIFTY26JUL24500CE", qty=50, ltp=100.0)],
        as_of_days=5.0,
    )
    assert req.as_of_days == 5.0


# ── 3. Mandatory scenario — as_of_days=None is a complete no-op ───────


def test_as_of_days_none_is_byte_identical_to_the_pre_existing_default_path():
    """The exact same positional call, with and without the new trailing
    kwargs, must produce an identical result — the no-op invariant."""
    _clear_leg_curve_cache()
    legs = _bull_call_legs()
    eval_T = 14 / 365.0

    # Old-style call site (pre-feature): no as_of_days/current_dte_days
    # kwargs at all — exercises the pure default-parameter path.
    curve_old, slices_old, max_p_old, max_l_old, rr_old = _strategy_compute_curves(
        legs, S, SPAN, PTS, N_SLICES, eval_T, SPAN_SIGMAS,
    )
    _clear_leg_curve_cache()
    # New-style call, explicit as_of_days=None.
    curve_new, slices_new, max_p_new, max_l_new, rr_new = _strategy_compute_curves(
        legs, S, SPAN, PTS, N_SLICES, eval_T, SPAN_SIGMAS,
        as_of_days=None, current_dte_days=eval_T * 365.0,
    )

    assert curve_old == curve_new, (
        "as_of_days=None must be byte-identical to omitting the parameter entirely"
    )
    assert slices_old == slices_new
    assert max_p_old == max_p_new
    assert max_l_old == max_l_new
    assert rr_old == rr_new


def test_as_of_days_none_cache_key_is_byte_identical_to_pre_feature_format():
    """The outer short-circuit cache key for a default (as_of_days=None)
    request must hash to the SAME bytes it did before this field existed
    — i.e. the key payload must never carry an `as_of_days` entry at all
    (not even `None`) when the caller didn't set it."""
    req = StrategyRequest(
        legs=[
            StrategyLeg(symbol="NIFTY24500CE", qty=50, avg_cost=120.0, ltp=100.0),
            StrategyLeg(symbol="NIFTY24700CE", qty=-50, avg_cost=35.0, ltp=50.0),
        ],
        spot=24500.0, span_pct=0.10, points=21,
    )
    import hashlib
    import json

    sorted_legs = sorted(
        [
            (
                (leg.symbol or "").upper().strip(),
                int(leg.qty),
                round(float(leg.avg_cost), 6) if leg.avg_cost is not None else None,
                round(float(leg.ltp), 6) if leg.ltp is not None else None,
                round(float(leg.iv), 6) if leg.iv is not None else None,
                leg.expiry,
            )
            for leg in req.legs
        ],
        key=lambda t: (t[0], t[1]),
    )
    pre_feature_payload = json.dumps(
        {
            "legs":        sorted_legs,
            "spot":        round(float(req.spot), 6) if req.spot is not None else None,
            "span_pct":    round(float(req.span_pct), 6) if req.span_pct is not None else None,
            "span_sigmas": round(float(req.span_sigmas), 6),
            "points":      int(req.points),
            "time_slices": int(req.time_slices),
        },
        separators=(",", ":"), sort_keys=True,
    ).encode()
    expected_key = hashlib.blake2b(pre_feature_payload, digest_size=16).hexdigest()
    assert _strategy_cache_key(req) == expected_key, (
        "A default (as_of_days=None) request's cache key must match the "
        "exact pre-feature hash — as_of_days must never be injected into "
        "the key payload when unset"
    )


def test_as_of_days_none_vs_nonnull_cache_keys_differ():
    base_legs = [StrategyLeg(symbol="NIFTY24500CE", qty=50, avg_cost=120.0, ltp=100.0)]
    req_default = StrategyRequest(legs=base_legs, spot=24500.0)
    req_as_of = StrategyRequest(legs=base_legs, spot=24500.0, as_of_days=5.0)
    assert _strategy_cache_key(req_default) != _strategy_cache_key(req_as_of)


def test_two_different_as_of_days_values_produce_different_cache_keys():
    """Each distinct slider position must get its own outer-cache entry
    — a drag to as_of_days=5 must never read back a sibling drag's
    as_of_days=10 cached response within the 5s TTL."""
    base_legs = [StrategyLeg(symbol="NIFTY24500CE", qty=50, avg_cost=120.0, ltp=100.0)]
    req_a = StrategyRequest(legs=base_legs, spot=24500.0, as_of_days=5.0)
    req_b = StrategyRequest(legs=base_legs, spot=24500.0, as_of_days=10.0)
    assert _strategy_cache_key(req_a) != _strategy_cache_key(req_b)


# ── 4. Mandatory scenario — mid-range value sits between today and expiry ──


def test_mid_range_as_of_days_curve_is_between_today_and_expiry():
    """A halfway as_of_days value must produce a today_value curve that,
    at every spot grid point, sits between the real today_value and the
    expiry_value — regardless of whether option value is locally
    increasing or decreasing in T at that point."""
    _clear_leg_curve_cache()
    T_years = 14 / 365.0
    legs = _single_long_ce(T_years)
    eval_T = T_years
    current_dte_days = eval_T * 365.0

    curve_today, *_ = _strategy_compute_curves(
        legs, S, SPAN, PTS, N_SLICES, eval_T, SPAN_SIGMAS,
    )
    _clear_leg_curve_cache()
    curve_mid, *_ = _strategy_compute_curves(
        legs, S, SPAN, PTS, N_SLICES, eval_T, SPAN_SIGMAS,
        as_of_days=current_dte_days / 2.0, current_dte_days=current_dte_days,
    )

    assert len(curve_today) == len(curve_mid)
    n_strictly_between = 0
    for pt_today, pt_mid in zip(curve_today, curve_mid):
        lo = min(pt_today["today_value"], pt_today["expiry_value"])
        hi = max(pt_today["today_value"], pt_today["expiry_value"])
        # today_value is unaffected by as_of_days when as_of_days is None;
        # pt_mid["today_value"] is the what-if reprice.
        assert lo - 0.01 <= pt_mid["today_value"] <= hi + 0.01, (
            f"mid-range today_value {pt_mid['today_value']} at spot "
            f"{pt_mid['spot']} is not between today ({pt_today['today_value']}) "
            f"and expiry ({pt_today['expiry_value']})"
        )
        # expiry_value / spot must be completely untouched by the override.
        assert pt_mid["expiry_value"] == pt_today["expiry_value"]
        assert pt_mid["spot"] == pt_today["spot"]
        if abs(pt_mid["today_value"] - pt_today["today_value"]) > 0.01:
            n_strictly_between += 1
    assert n_strictly_between > 0, (
        "the mid-range reprice must actually differ from the real today curve "
        "somewhere on the grid — otherwise the slider would be a no-op"
    )


# ── 5. Mandatory scenario — as_of_days=0 matches the expiry curve exactly ──


def test_as_of_days_zero_matches_expiry_curve_exactly_single_expiry_basket():
    """For a single-expiry basket (eval_T == every leg's own T_years),
    as_of_days=0 must produce a today_value curve EXACTLY equal (not
    merely close) to expiry_value — both paths collapse to the identical
    `np.maximum(0, S-K)` / `np.maximum(0, K-S)` intrinsic formula over
    the identical S_grid, net of the identical total_cost."""
    _clear_leg_curve_cache()
    T_years = 14 / 365.0
    legs = _bull_call_legs(T_years)
    eval_T = T_years
    current_dte_days = eval_T * 365.0

    curve, *_ = _strategy_compute_curves(
        legs, S, SPAN, PTS, N_SLICES, eval_T, SPAN_SIGMAS,
        as_of_days=0.0, current_dte_days=current_dte_days,
    )
    for pt in curve:
        assert pt["today_value"] == pt["expiry_value"], (
            f"as_of_days=0 today_value {pt['today_value']} must exactly equal "
            f"expiry_value {pt['expiry_value']} at spot {pt['spot']}"
        )


def test_as_of_days_zero_matches_expiry_curve_exactly_put_leg():
    """Same exact-match guarantee for a put leg (intrinsic max(K-S,0))."""
    _clear_leg_curve_cache()
    T_years = 14 / 365.0
    legs = [
        {"kind": "opt", "strike": 24500, "opt_type": "PE", "qty": 50,
         "entry_price": 80.0, "T_years": T_years, "sigma": 0.18,
         "scale_ratio": 1.0},
    ]
    eval_T = T_years
    curve, *_ = _strategy_compute_curves(
        legs, S, SPAN, PTS, N_SLICES, eval_T, SPAN_SIGMAS,
        as_of_days=0.0, current_dte_days=eval_T * 365.0,
    )
    for pt in curve:
        assert pt["today_value"] == pt["expiry_value"]


def test_as_of_days_zero_with_already_expired_basket_also_matches_exactly():
    """current_dte_days<=0 (already at/past expiry) forces elapsed=1
    regardless of the requested as_of_days — still an exact intrinsic
    match."""
    _clear_leg_curve_cache()
    legs = _bull_call_legs(T_years=0.0)
    curve, *_ = _strategy_compute_curves(
        legs, S, SPAN, PTS, N_SLICES, 0.0, SPAN_SIGMAS,
        as_of_days=3.0, current_dte_days=0.0,
    )
    for pt in curve:
        assert pt["today_value"] == pt["expiry_value"]


# ── 6. Mandatory scenario — leg-curve cache is never poisoned ─────────


def test_as_of_days_request_never_writes_to_leg_curve_cache():
    """A non-null as_of_days request must never create a _LEG_CURVE_CACHE
    entry — no get, no put — mirroring test_t0_never_writes_to_cache for
    the pre-existing eval_T<=0 branch."""
    _clear_leg_curve_cache()
    legs = _bull_call_legs()
    eval_T = 14 / 365.0

    with _options_mod._LEG_CURVE_CACHE_LOCK:
        assert len(_options_mod._LEG_CURVE_CACHE) == 0

    _strategy_compute_curves(
        legs, S, SPAN, PTS, N_SLICES, eval_T, SPAN_SIGMAS,
        as_of_days=5.0, current_dte_days=eval_T * 365.0,
    )

    with _options_mod._LEG_CURVE_CACHE_LOCK:
        assert len(_options_mod._LEG_CURVE_CACHE) == 0, (
            "as_of_days must not write any entry into _LEG_CURVE_CACHE"
        )


def test_as_of_days_request_does_not_disturb_an_existing_cache_entry():
    """A pre-existing cache entry under the as_of_days-irrelevant key
    (leg geometry/span/points/slices only) must be left completely
    untouched by an as_of_days bypass call."""
    _clear_leg_curve_cache()
    from backend.api.routes.options import _leg_curve_cache_get, _leg_curve_cache_key, _leg_curve_cache_put

    legs = _bull_call_legs()
    eval_T = 14 / 365.0
    key = _leg_curve_cache_key(legs, SPAN, SPAN_SIGMAS, PTS, N_SLICES)
    payload = {
        "expiry_values_norm": [1.0, 2.0],
        "x_ratios":           [0.9, 1.1],
        "slices_norm":        [],
        "max_profit":         42.0,
        "max_loss":           -42.0,
        "rr_ratio":           1.0,
    }
    _leg_curve_cache_put(key, payload)

    _strategy_compute_curves(
        legs, S, SPAN, PTS, N_SLICES, eval_T, SPAN_SIGMAS,
        as_of_days=5.0, current_dte_days=eval_T * 365.0,
    )

    with _options_mod._LEG_CURVE_CACHE_LOCK:
        stored = _options_mod._LEG_CURVE_CACHE[key]
    assert stored[1] == payload, (
        "an as_of_days call must not mutate an existing cache entry under its key"
    )


def test_subsequent_default_request_after_an_as_of_days_drag_gets_the_correctly_cached_normal_curve():
    """The mandatory cache-poisoning scenario end-to-end: a slider drag
    (as_of_days=5) followed by a reset (as_of_days=None, i.e. the
    default) must leave the default request's leg-curve cache behavior
    completely unaffected — the default request still populates/reads
    the SAME cache entry a sequence of pure-default requests would.
    """
    _clear_leg_curve_cache()
    legs = _bull_call_legs()
    eval_T = 14 / 365.0
    current_dte_days = eval_T * 365.0

    # 1) A pure default request populates the leg-curve cache (cold miss).
    curve_default_before, slices_before, max_p_before, max_l_before, rr_before = (
        _strategy_compute_curves(
            legs, S, SPAN, PTS, N_SLICES, eval_T, SPAN_SIGMAS,
        )
    )
    with _options_mod._LEG_CURVE_CACHE_LOCK:
        assert len(_options_mod._LEG_CURVE_CACHE) == 1, (
            "a pure default request must populate the leg-curve cache exactly "
            "as it did before this feature existed"
        )

    # 2) A slider drag — must not touch that cache entry at all.
    _strategy_compute_curves(
        legs, S, SPAN, PTS, N_SLICES, eval_T, SPAN_SIGMAS,
        as_of_days=5.0, current_dte_days=current_dte_days,
    )
    with _options_mod._LEG_CURVE_CACHE_LOCK:
        assert len(_options_mod._LEG_CURVE_CACHE) == 1, (
            "an as_of_days request must not add a second entry nor evict the "
            "existing default entry"
        )

    # 3) Reset to default (as_of_days=None) — must hit the SAME cache entry
    # from step 1 and return the identical, correctly-cached normal curve.
    curve_default_after, slices_after, max_p_after, max_l_after, rr_after = (
        _strategy_compute_curves(
            legs, S, SPAN, PTS, N_SLICES, eval_T, SPAN_SIGMAS,
            as_of_days=None, current_dte_days=current_dte_days,
        )
    )
    assert curve_default_after == curve_default_before
    assert slices_after == slices_before
    assert max_p_after == max_p_before
    assert max_l_after == max_l_before
    assert rr_after == rr_before


# ── 7. Stale-code / SSOT guard — source still carries the cache machinery ──


def test_compute_curves_source_still_references_leg_curve_cache_machinery():
    """The pre-existing cache hit/miss machinery must remain textually
    present in _strategy_compute_curves — the new as_of_days branch is an
    early return alongside it, not a replacement."""
    src = inspect.getsource(_strategy_compute_curves)
    for needle in ("_lc_hit", "_leg_curve_cache_get", "_leg_curve_cache_put",
                   "multileg_intermediate_curves"):
        assert needle in src, f"_strategy_compute_curves must still reference {needle}"


def test_as_of_days_override_reuses_accumulate_leg_slice_not_a_new_formula():
    """SSOT — the override helper must call `_accumulate_leg_slice`, the
    same machinery `multileg_intermediate_curves` already uses, rather
    than a second, independently-derived reprice path."""
    src = inspect.getsource(_options_mod._strategy_apply_as_of_days_override)
    assert "_accumulate_leg_slice" in src
