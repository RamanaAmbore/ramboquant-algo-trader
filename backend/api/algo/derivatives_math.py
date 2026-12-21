"""Black-Scholes / Black-76 / generalised-BS math kernels, greeks core and probability helpers.

Extracted verbatim from backend/api/algo/derivatives.py (no behaviour change);
the facade re-exports every name below.
"""

from __future__ import annotations

import math
import numpy as np

DEFAULT_RISK_FREE   = 0.07     # 7% annualized

DEFAULT_DTE_DAYS    = 7        # fallback when neither row.expiry nor symbol parse yields a date

DEFAULT_IV          = 0.15     # 15% annualized — fallback when calibration fails

SECONDS_PER_YEAR    = 365 * 24 * 60 * 60

def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))

# A&S 7.1.26 polynomial approximation for erf (max err 1.5e-7). Used by
# the vectorized BS helpers below — scipy isn't a project dep and
# `np.vectorize(math.erf)` is just a loop wrapper (no SIMD). The
# polynomial evaluates entirely in NumPy ufuncs so the whole array gets
# C-level vectorization. Accuracy is ~5 orders of magnitude better than
# the operator's typical 2-decimal payoff display precision.
_AS_A1 =  0.254829592

_AS_A2 = -0.284496736

_AS_A3 =  1.421413741

_AS_A4 = -1.453152027

_AS_A5 =  1.061405429

_AS_P  =  0.3275911

def _erf_vec(x: np.ndarray) -> np.ndarray:
    x  = np.asarray(x, dtype=np.float64)
    sign = np.where(x >= 0.0, 1.0, -1.0)
    ax = np.abs(x)
    t  = 1.0 / (1.0 + _AS_P * ax)
    y  = 1.0 - ((((_AS_A5 * t + _AS_A4) * t + _AS_A3) * t + _AS_A2) * t + _AS_A1) \
              * t * np.exp(-ax * ax)
    return sign * y

_INV_SQRT_2 = 1.0 / math.sqrt(2.0)

def _norm_cdf_vec(x: np.ndarray) -> np.ndarray:
    return 0.5 * (1.0 + _erf_vec(x * _INV_SQRT_2))

def _black_scholes_vec(S_arr: np.ndarray, K: float, T_years: float,
                       r: float, sigma: float, opt_type: str) -> np.ndarray:
    """Vectorized BS over an array of spots. K, T, sigma, opt_type are
    leg-level scalars. Returns a same-shape ndarray of per-share prices.
    Matches the scalar `black_scholes` output to ~1e-7 (A&S erf bound)."""
    S_arr = np.asarray(S_arr, dtype=np.float64)
    if K <= 0:
        return np.zeros_like(S_arr)
    # Degenerate: at/past expiry or zero vol → intrinsic.
    if T_years <= 0 or sigma <= 0:
        if opt_type == "CE":
            return np.maximum(0.0, S_arr - K)
        return np.maximum(0.0, K - S_arr)
    sqrt_T = math.sqrt(T_years)
    # Mask S<=0 to 1.0 inside the log so we don't get -inf; we zero
    # those entries at the end with `np.where(valid, ...)`.
    valid = S_arr > 0
    safe_S = np.where(valid, S_arr, 1.0)
    d1 = (np.log(safe_S / K) + (r + sigma * sigma / 2.0) * T_years) \
         / (sigma * sqrt_T)
    d2 = d1 - sigma * sqrt_T
    disc = math.exp(-r * T_years)
    if opt_type == "CE":
        prices = safe_S * _norm_cdf_vec(d1) - K * disc * _norm_cdf_vec(d2)
    else:
        prices = K * disc * _norm_cdf_vec(-d2) - safe_S * _norm_cdf_vec(-d1)
    return np.where(valid, prices, 0.0)

def _black_76_vec(F_arr: np.ndarray, K: float, T_years: float,
                  r: float, sigma: float, opt_type: str) -> np.ndarray:
    """Vectorized Black-76 (options on futures, cost-of-carry b=0) over
    an array of futures/forward prices. Parallel to `_black_scholes_vec()`
    — see the module comment above `_gbs_price()` for the b=0 (futures)
    vs b=r (cash spot) story. Used for MCX commodity payoff curves, whose
    "spot" is resolved as the matching futures contract price. Matches
    the scalar `black_76()` output to ~1e-7 (A&S erf bound)."""
    F_arr = np.asarray(F_arr, dtype=np.float64)
    if K <= 0:
        return np.zeros_like(F_arr)
    # Degenerate: at/past expiry or zero vol → intrinsic. Model-
    # independent — same reasoning as `_black_scholes_vec()`.
    if T_years <= 0 or sigma <= 0:
        if opt_type == "CE":
            return np.maximum(0.0, F_arr - K)
        return np.maximum(0.0, K - F_arr)
    sqrt_T = math.sqrt(T_years)
    valid = F_arr > 0
    safe_F = np.where(valid, F_arr, 1.0)
    # b=0 drops the (r + sigma²/2)·T drift to just sigma²/2·T; both
    # terms share the SAME discount factor (disc), unlike plain BS where
    # only the strike term is discounted (the spot term's own growth
    # factor cancels against the discount at b=r).
    d1 = (np.log(safe_F / K) + (sigma * sigma / 2.0) * T_years) / (sigma * sqrt_T)
    d2 = d1 - sigma * sqrt_T
    disc = math.exp(-r * T_years)
    if opt_type == "CE":
        prices = disc * (safe_F * _norm_cdf_vec(d1) - K * _norm_cdf_vec(d2))
    else:
        prices = disc * (K * _norm_cdf_vec(-d2) - safe_F * _norm_cdf_vec(-d1))
    return np.where(valid, prices, 0.0)

def _gbs_d1_d2(S: float, K: float, T_years: float, b: float,
               sigma: float) -> tuple[float, float, float]:
    sqrt_T = math.sqrt(T_years)
    d1 = (math.log(S / K) + (b + sigma * sigma / 2.0) * T_years) / (sigma * sqrt_T)
    d2 = d1 - sigma * sqrt_T
    return d1, d2, sqrt_T

def _gbs_price(S: float, K: float, T_years: float, r: float, b: float,
               sigma: float, opt_type: str) -> float:
    """
    Generalized Black-Scholes-Merton price, parameterized by cost-of-
    carry `b` (`b=r` → plain BS cash-spot; `b=0` → Black-76 futures).
    Shared core — see module-level comment block above. Not exported;
    callers use `black_scholes()`/`black_76()`.
    """
    if S <= 0 or K <= 0:
        return 0.0
    # Degenerate cases — at expiry or zero vol → intrinsic. Model-
    # independent: at T=0 every discount/growth factor is 1 regardless
    # of b, so this reduces to the same intrinsic value either way.
    if T_years <= 0 or sigma <= 0:
        if opt_type == "CE":
            return max(0.0, S - K)
        return max(0.0, K - S)

    d1, d2, sqrt_T = _gbs_d1_d2(S, K, T_years, b, sigma)
    growth = math.exp((b - r) * T_years)
    disc   = math.exp(-r * T_years)
    if opt_type == "CE":
        return S * growth * _norm_cdf(d1) - K * disc * _norm_cdf(d2)
    return K * disc * _norm_cdf(-d2) - S * growth * _norm_cdf(-d1)

def _gbs_implied_vol(price: float, S: float, K: float, T_years: float,
                     r: float, b: float, opt_type: str,
                     *, max_iter: int = 80, tol: float = 1e-3) -> float:
    """Shared bisection IV solver for the `_gbs_price()` family. Not
    exported; callers use `implied_vol()`/`implied_vol_76()`."""
    if price <= 0 or S <= 0 or K <= 0 or T_years <= 0:
        return DEFAULT_IV

    intrinsic = max(0.0, S - K) if opt_type == "CE" else max(0.0, K - S)
    if price <= intrinsic + 0.05:
        # All intrinsic — vol is undefined; return a small positive number
        # so downstream re-pricing is well-behaved (price won't change much
        # from spot moves on a deep-ITM contract anyway).
        return 0.0001

    lo, hi = 0.0001, 5.0
    p_lo = _gbs_price(S, K, T_years, r, b, lo, opt_type)
    p_hi = _gbs_price(S, K, T_years, r, b, hi, opt_type)
    # If the target price is outside the bracket, fall back.
    if not (p_lo - 0.5 <= price <= p_hi + 0.5):
        return DEFAULT_IV

    for _ in range(max_iter):
        mid   = 0.5 * (lo + hi)
        p_mid = _gbs_price(S, K, T_years, r, b, mid, opt_type)
        if abs(p_mid - price) < tol:
            return mid
        if p_mid < price:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)

def _norm_pdf(x: float) -> float:
    return math.exp(-x * x / 2.0) / math.sqrt(2.0 * math.pi)

def _gbs_greeks(S: float, K: float, T_years: float, r: float, b: float,
                sigma: float, opt_type: str, *, db_dr: float = 1.0) -> dict:
    """
    Generalized BSM Greeks, parameterized by cost-of-carry `b`. Shared
    core for `greeks()` (`b=r`) and `greeks_76()` (`b=0`) — see the
    module-level comment block above `_gbs_price()` for the full
    derivation/verification story. Not exported; callers use
    `greeks()`/`greeks_76()`.

    Returned fields (trader-friendly units — theta per day, vega/rho
    per 1 %):

      delta:  ∂price/∂spot      (dimensionless; multiply by qty for $-delta)
      gamma:  ∂²price/∂spot²    (per ₹1 spot move; tiny number for index opts)
      theta:  ∂price/∂time      (decimal: PER DAY — divide annual θ by 365)
      vega:   ∂price/∂σ         (per 1 % IV change — divide raw vega by 100)
      rho:    total dprice/dr, accounting for `b`'s own dependence on
              `r` via `db_dr` (`db_dr=1` when `b≡r` — stock case, a rate
              shift also shifts `b`; `db_dr=0` when `b≡0` always —
              futures case, a rate shift leaves `b` fixed) — per 1 %
              rate change, divide raw rho by 100.

    Degenerate cases (T ≤ 0, σ ≤ 0) return zeros for everything except
    delta, where intrinsic-direction is preserved (calls → 1 if ITM,
    puts → -1 if ITM) — model-independent, since every growth/discount
    factor is 1 at T=0 regardless of `b`.
    """
    if S <= 0 or K <= 0:
        return {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "rho": 0.0}
    if T_years <= 0 or sigma <= 0:
        if opt_type == "CE":
            d = 1.0 if S > K else 0.0
        else:
            d = -1.0 if S < K else 0.0
        return {"delta": d, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "rho": 0.0}

    d1, d2, sqrt_T = _gbs_d1_d2(S, K, T_years, b, sigma)
    growth = math.exp((b - r) * T_years)
    disc   = math.exp(-r * T_years)
    nd1 = _norm_pdf(d1)
    Nd1 = _norm_cdf(d1)
    Nd2 = _norm_cdf(d2)

    # Theta/rho are written in the call/put-specific closed forms below
    # (not `-T*price + T*S*delta*db_dr` / a single shared theta
    # expression) so that at b=r, db_dr=1 every `(r-b)` / `(db_dr-1)` /
    # `(1-db_dr)` factor is an EXACT IEEE754 0.0 (0.0 * finite == 0.0,
    # no rounding), leaving the remaining term float-op-identical to
    # the original pre-refactor `greeks()` expression — verified by a
    # same-process, no-literal regression test against the frozen
    # pre-refactor implementation (see test_derivatives_vec.py). Rho's
    # two forms are both algebraically equal to the general chain-rule
    # result `-T*price + T*S*delta*db_dr`, just rearranged per
    # call/put so each reduces to its own original expression exactly.
    if opt_type == "CE":
        delta    = growth * Nd1
        theta_yr = (-S * growth * nd1 * sigma / (2.0 * sqrt_T)
                    + S * (r - b) * growth * Nd1
                    - r * K * disc * Nd2)
        rho_raw  = (K * T_years * disc * Nd2
                    + T_years * S * growth * Nd1 * (db_dr - 1.0))
    else:
        Nmd1 = _norm_cdf(-d1)
        Nmd2 = _norm_cdf(-d2)
        delta    = growth * (Nd1 - 1.0)
        theta_yr = (-S * growth * nd1 * sigma / (2.0 * sqrt_T)
                    - S * (r - b) * growth * Nmd1
                    + r * K * disc * Nmd2)
        rho_raw  = (-K * T_years * disc * Nmd2
                    + T_years * S * growth * Nmd1 * (1.0 - db_dr))

    gamma    = growth * nd1 / (S * sigma * sqrt_T)
    vega_raw = S * growth * nd1 * sqrt_T

    # Trader-friendly units.
    return {
        "delta": delta,
        "gamma": gamma,
        "theta": theta_yr / 365.0,        # per day
        "vega":  vega_raw / 100.0,        # per 1 % IV
        "rho":   rho_raw  / 100.0,        # per 1 % rate
    }

def prob_above(S: float, K: float, T_years: float, r: float, sigma: float,
               *, drift: "float | None" = None) -> float:
    """
    P(S_T ≥ K) under the risk-neutral log-normal assumption. Uses the
    standard d2 form. Floors / ceilings at 0/1 when σ ≤ 0 or T ≤ 0 —
    those collapse to deterministic outcomes.

    `drift` is the risk-neutral drift of the underlying's log-price —
    `r` for a cash spot (plain BS; the default, `drift=None` → `drift=r`,
    keeps every existing caller byte-identical), `0` for a futures/
    forward price (MCX commodities — a futures price is already a
    risk-neutral martingale, no additional drift). Kept as an explicit
    generic parameter here (not an `is_mcx` flag) so this math-core
    function stays agnostic of any particular caller's instrument class
    — mirrors how `_gbs_price()` takes a generic cost-of-carry `b`.
    """
    if S <= 0 or K <= 0:
        return 0.0
    if T_years <= 0 or sigma <= 0:
        return 1.0 if S > K else 0.0
    mu = r if drift is None else drift
    sqrt_T = math.sqrt(T_years)
    d2 = (math.log(S / K) + (mu - sigma * sigma / 2.0) * T_years) / (sigma * sqrt_T)
    return _norm_cdf(d2)
