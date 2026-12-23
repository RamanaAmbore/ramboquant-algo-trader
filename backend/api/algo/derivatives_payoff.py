"""Payoff-curve, intermediate-curve, breakeven, probability-of-profit and extremes helpers.

Extracted verbatim from backend/api/algo/derivatives.py (no behaviour change);
the facade re-exports every name below.
"""

from __future__ import annotations

import numpy as np
from backend.api.algo.derivatives_math import DEFAULT_IV, DEFAULT_RISK_FREE, _black_76_vec, _black_scholes_vec, prob_above


def payoff_curve(*, S: float, K: float, T_years: float, r: float,
                 sigma: float, opt_type: str, qty: int,
                 entry_price: float, span_pct: float = 0.10,
                 points: int = 51, is_mcx: bool = False) -> list[dict]:
    """
    Build a list of {spot, today_value, expiry_value} entries spanning
    ±span_pct around the current spot. `today_value` uses Black-Scholes
    (current DTE + IV); `expiry_value` is the intrinsic payoff. Both are
    P&L for the WHOLE position (already multiplied by qty), net of
    `entry_price * qty`, so they read as "money you'd make/lose" rather
    than "what the option's worth".

    `is_mcx` (MCX commodity underlying — `S` is a futures contract
    price, not cash spot) selects `_black_76_vec()` instead of
    `_black_scholes_vec()` for `today_value`. Defaults to False so
    non-MCX callers are byte-identical to before this parameter existed.

    Used by the /admin/options payoff chart — the operator sees today's
    curve (with time value) sitting above the expiry curve (intrinsic),
    converging as DTE → 0.
    """
    if S <= 0 or qty == 0 or points < 2:
        return []
    S_grid = np.linspace(S * (1.0 - span_pct), S * (1.0 + span_pct), points)
    cost   = entry_price * qty   # signed
    vec_fn = _black_76_vec if is_mcx else _black_scholes_vec
    today_vals  = vec_fn(S_grid, K, T_years, r, sigma, opt_type) * qty - cost
    if opt_type == "CE":
        intrinsic = np.maximum(0.0, S_grid - K)
    else:
        intrinsic = np.maximum(0.0, K - S_grid)
    expiry_vals = intrinsic * qty - cost
    return [
        {"spot":         round(float(S_grid[i]),       4),
         "today_value":  round(float(today_vals[i]),   2),
         "expiry_value": round(float(expiry_vals[i]),  2)}
        for i in range(points)
    ]

def _leg_today_expiry_arrays(
    leg: dict,
    S_grid: "np.ndarray",
    r: float,
    eval_T: "float | None",
) -> "tuple[np.ndarray, np.ndarray]":
    """Return *(today_values, expiry_values)* for a single leg, both already
    multiplied by *qty*.

    *S_grid* is the spot axis for the chart. *r* is the risk-free rate.
    *eval_T* is the near-leg expiry horizon for calendar/diagonal spreads
    (None → intrinsic at T=0 for all legs).

    A leg carrying `is_mcx: True` (set by `_strategy_build_option_leg()`
    via `is_mcx_underlying()`) is priced with `_black_76_vec()` instead
    of `_black_scholes_vec()` — the leg's resolved spot is a futures
    contract price, not cash spot. Absent/False `is_mcx` keeps the
    exact BS path.
    """
    kind  = leg.get("kind") or "opt"
    qty   = int(leg["qty"])
    scale = float(leg.get("scale_ratio") or 1.0)
    s_leg = S_grid * scale

    if kind == "fut":
        today_arr  = s_leg * qty
        expiry_arr = s_leg * qty
        return today_arr, expiry_arr

    K       = float(leg["strike"])
    opt     = leg["opt_type"]
    T_yrs   = float(leg.get("T_years") or 0)
    sig     = float(leg.get("sigma") or DEFAULT_IV)
    vec_fn  = _black_76_vec if leg.get("is_mcx") else _black_scholes_vec

    today_arr = vec_fn(s_leg, K, T_yrs, r, sig, opt) * qty

    if eval_T is not None and T_yrs > eval_T:
        T_remaining = T_yrs - eval_T
        expiry_arr = vec_fn(s_leg, K, T_remaining, r, sig, opt) * qty
    else:
        if opt == "CE":
            intrinsic = np.maximum(0.0, s_leg - K)
        else:
            intrinsic = np.maximum(0.0, K - s_leg)
        expiry_arr = intrinsic * qty

    return today_arr, expiry_arr

def _slice_fractions(time_slices: int) -> list[float]:
    if time_slices <= 0:
        return []
    return [(i + 1) / (time_slices + 1) for i in range(time_slices)]

def _slice_label(days_left: float) -> str:
    """Compact label for a time-slice. Rounds to whole days when the
    remaining DTE is ≥ 1 day, falls back to hours below that so a 3-h
    slice on an expiry-day position doesn't display as `T-0d`."""
    if days_left >= 1:
        return f"T-{days_left:.0f}d"
    return f"T-{max(0.0, days_left * 24):.0f}h"

def intermediate_curves(*, S: float, K: float, T_years: float, r: float,
                        sigma: float, opt_type: str, qty: int,
                        entry_price: float, span_pct: float = 0.10,
                        points: int = 51, time_slices: int = 0,
                        is_mcx: bool = False) -> list[dict]:
    """
    Single-leg companion to `payoff_curve`. Produces N intermediate-DTE
    Black-Scholes curves between Today (full T_years) and Expiry (T=0).
    Empty list when `time_slices <= 0` or `T_years <= 0` (no decay to
    visualise on a same-day position).

    `is_mcx` selects `_black_76_vec()` instead of `_black_scholes_vec()`
    — see `payoff_curve()`'s docstring for the same convention. Defaults
    to False so non-MCX callers are byte-identical to before this
    parameter existed.
    """
    fractions = _slice_fractions(time_slices)
    if S <= 0 or qty == 0 or points < 2 or not fractions or T_years <= 0:
        return []
    S_grid = np.linspace(S * (1.0 - span_pct), S * (1.0 + span_pct), points)
    cost = entry_price * qty
    vec_fn = _black_76_vec if is_mcx else _black_scholes_vec
    out: list[dict] = []
    for p in fractions:
        T_p = T_years * (1.0 - p)
        days_left = max(0.0, T_p * 365.0)
        bs_arr = vec_fn(S_grid, K, T_p, r, sigma, opt_type)
        values = [round(float(bs_arr[i]) * qty - cost, 2) for i in range(points)]
        out.append({
            "label":       _slice_label(days_left),
            "elapsed_pct": round(p, 3),
            "days_left":   round(days_left, 2),
            "values":      values,
        })
    return out

def _accumulate_leg_slice(legs: list[dict], S_grid, elapsed: float, r: float) -> "np.ndarray":
    """Compute the combined P&L array for all legs at a given time-elapsed fraction.

    Each option leg's T_years is scaled by (1 - elapsed). Futures contribute
    spot-linear payoff (theta-flat). Returns a numpy array of length len(S_grid).

    A leg carrying `is_mcx: True` is priced with `_black_76_vec()`
    instead of `_black_scholes_vec()` — see `_leg_today_expiry_arrays()`'s
    docstring for the same convention used by the Today/Expiry curves.
    """
    import numpy as np
    slice_arr = np.zeros(len(S_grid), dtype=np.float64)
    for l in legs:
        kind  = l.get("kind") or "opt"
        qty   = int(l["qty"])
        scale = float(l.get("scale_ratio") or 1.0)
        s_leg = S_grid * scale
        if kind == "fut":
            slice_arr += s_leg * qty
            continue
        K      = float(l["strike"])
        opt    = l["opt_type"]
        T_yrs  = float(l.get("T_years") or 0) * (1.0 - elapsed)
        sig    = float(l.get("sigma") or DEFAULT_IV)
        vec_fn = _black_76_vec if l.get("is_mcx") else _black_scholes_vec
        slice_arr += vec_fn(s_leg, K, T_yrs, r, sig, opt) * qty
    return slice_arr

def multileg_intermediate_curves(legs: list[dict], *, S: float,
                                 r: float = DEFAULT_RISK_FREE,
                                 span_pct: float = 0.10,
                                 points: int = 51,
                                 time_slices: int = 0) -> list[dict]:
    """
    Multi-leg companion to `multileg_payoff_curve`. Each option leg's
    own `T_years` is scaled by `(1 − elapsed)`; futures stay linear in
    spot (theta-flat over the slice horizon). Label uses the longest-
    DTE option leg as the reference clock so a calendar/diagonal would
    label correctly — but v1 strategy enforces same-expiry across legs
    so all option legs share T_years anyway.
    """
    fractions = _slice_fractions(time_slices)
    if S <= 0 or not legs or points < 2 or not fractions:
        return []
    S_grid = np.linspace(S * (1.0 - span_pct), S * (1.0 + span_pct), points)
    total_cost = sum(float(l.get("entry_price") or 0) * int(l.get("qty") or 0)
                     for l in legs)
    base_T_years = max(
        (float(l.get("T_years") or 0) for l in legs
         if (l.get("kind") or "opt") == "opt"),
        default=0.0,
    )
    if base_T_years <= 0:
        return []
    out: list[dict] = []
    for p in fractions:
        T_label   = base_T_years * (1.0 - p)
        days_left = max(0.0, T_label * 365.0)
        slice_arr = _accumulate_leg_slice(legs, S_grid, p, r) - total_cost
        values = [round(float(slice_arr[i]), 2) for i in range(len(S_grid))]
        out.append({
            "label":       _slice_label(days_left),
            "elapsed_pct": round(p, 3),
            "days_left":   round(days_left, 2),
            "values":      values,
        })
    return out

def find_breakevens(curve: list[dict], *, key: str = "expiry_value"
                    ) -> list[float]:
    """
    Linear-interpolated zero-crossings on `curve[*][key]`. Iron-condor-
    shaped strategies have 2 breakevens; verticals usually have 1; a
    fully ITM/OTM strategy has 0.
    """
    if len(curve) < 2:
        return []
    out: list[float] = []
    for i in range(len(curve) - 1):
        a, b = curve[i], curve[i + 1]
        ya, yb = a[key], b[key]
        if ya == 0.0:
            out.append(float(a["spot"]))
            continue
        if (ya < 0) != (yb < 0):
            xa, xb = a["spot"], b["spot"]
            t = ya / (ya - yb)   # linear interp
            out.append(round(xa + t * (xb - xa), 2))
    # Don't double-report the endpoint when ya was exactly zero AND the
    # next segment crosses immediately.
    return sorted(set(round(x, 2) for x in out))

def multileg_breakevens(legs: list[dict], *, S: float, span_pct: float,
                        eval_T: "float | None" = None,
                        r: float = DEFAULT_RISK_FREE) -> list[float]:
    """Exact expiry-P&L zero-crossings inside the chart window.

    `find_breakevens()` interpolates the drawn grid, which is centred on
    spot, so a zero that shares a cell with a strike kink moves with every
    spot tick. Here the same expiry function the curve uses
    (`_leg_today_expiry_arrays`) is sampled on the grid PLUS every strike
    kink (K / scale_ratio), so each bracket between samples is linear (or
    smooth for a calendar's far leg) and a vectorised bisection lands on
    the true root, independent of where spot is.
    """
    if S <= 0 or not legs:
        return []
    lo_w, hi_w = S * (1.0 - span_pct), S * (1.0 + span_pct)
    total_cost = sum(float(l.get("entry_price") or 0) * int(l.get("qty") or 0)
                     for l in legs)

    def f(x: "np.ndarray") -> "np.ndarray":
        acc = np.zeros(len(x), dtype=np.float64)
        for l in legs:
            acc += _leg_today_expiry_arrays(l, x, r, eval_T)[1]
        return acc - total_cost

    kinks = [float(l["strike"]) / float(l.get("scale_ratio") or 1.0)
             for l in legs if (l.get("kind") or "opt") != "fut"]
    xs = np.unique(np.concatenate([
        np.linspace(lo_w, hi_w, 401),
        np.array([k for k in kinks if lo_w < k < hi_w], dtype=np.float64),
    ]))
    ys = f(xs)
    roots = [float(x) for x in xs[ys == 0.0]]
    idx = np.nonzero((ys[:-1] * ys[1:]) < 0.0)[0]
    if len(idx):
        a, b = xs[idx].copy(), xs[idx + 1].copy()
        fa = ys[idx].copy()
        for _ in range(60):
            m = 0.5 * (a + b)
            fm = f(m)
            left = (fa * fm) <= 0.0
            b = np.where(left, m, b)
            a = np.where(left, a, m)
            fa = np.where(left, fa, fm)
        roots += [float(v) for v in 0.5 * (a + b)]
    return sorted(set(round(x, 2) for x in roots))

def multileg_pop(curve: list[dict], *, S: float, T_years: float,
                 sigma: float, r: float = DEFAULT_RISK_FREE,
                 key: str = "expiry_value",
                 drift: "float | None" = None) -> float:
    """
    Probability that the strategy ends profitable AT EXPIRY under the
    risk-neutral log-normal assumption. Walks the expiry curve, finds
    every contiguous segment where value > 0, and sums
    `prob_above(low) - prob_above(high)` for each. Open-ended segments
    (extending to ∞ or 0) use the analytical limits.

    `drift` is passed straight through to `prob_above()` — see that
    function's docstring (`None` → `r`; pass `0.0` for a futures-
    underlying strategy, e.g. MCX commodities).
    """
    if not curve or T_years <= 0 or sigma <= 0:
        return 0.0
    # Build segments by sign. A single sweep — O(N).
    segs: list[tuple[float, float, bool]] = []   # (lo, hi, is_profit)
    cur_lo  = curve[0]["spot"]
    cur_pos = curve[0][key] > 0
    for i in range(1, len(curve)):
        a, b = curve[i - 1], curve[i]
        if (a[key] > 0) != (b[key] > 0):
            # Sign change — interpolate the crossing point.
            xa, xb = a["spot"], b["spot"]
            t = a[key] / (a[key] - b[key])
            cross = xa + t * (xb - xa)
            segs.append((cur_lo, cross, cur_pos))
            cur_lo, cur_pos = cross, b[key] > 0
    segs.append((cur_lo, curve[-1]["spot"], cur_pos))

    pop = 0.0
    first_spot = curve[0]["spot"]
    last_spot  = curve[-1]["spot"]
    for lo_s, hi_s, is_profit in segs:
        if not is_profit:
            continue
        # Treat the leftmost / rightmost segment as open-ended so the
        # operator's payoff curve doesn't artificially clip POP.
        lo_open = (abs(lo_s - first_spot) < 1e-6)
        hi_open = (abs(hi_s - last_spot)  < 1e-6)
        p_low  = prob_above(S, max(0.01, lo_s), T_years, r, sigma, drift=drift) if not lo_open else 1.0
        p_high = prob_above(S, max(0.01, hi_s), T_years, r, sigma, drift=drift) if not hi_open else 0.0
        pop += max(0.0, p_low - p_high)
    return min(1.0, max(0.0, pop))

def multileg_extremes(curve: list[dict], *, key: str = "expiry_value"
                      ) -> tuple[float, float]:
    """
    Numerical max profit / max loss off the expiry curve. NOTE: only as
    accurate as the curve's spot range — strategies with unbounded
    payoff (long call, short put) need the operator to widen the span
    or the route layer to flag those legs explicitly.
    """
    if not curve:
        return (0.0, 0.0)
    vals = [p[key] for p in curve]
    return (round(max(vals), 2), round(min(vals), 2))

def risk_reward_ratio(max_profit: float | None,
                      max_loss: float | None) -> float | None:
    """
    Risk-to-reward = max_profit / |max_loss|. Returns None for legs
    where the ratio isn't meaningful (one side is unbounded, or
    max_loss == 0). The route layer surfaces None as JSON null and the
    UI renders "∞" or "—".
    """
    if max_profit is None or max_loss is None:
        return None
    if max_loss == 0:
        return None
    return round(max_profit / abs(max_loss), 3)
