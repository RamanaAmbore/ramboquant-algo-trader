"""Hedge-proxy beta/R2/sigma math split out of hedge_proxies.py (pure no-behaviour extraction)."""

from __future__ import annotations
from typing import Optional

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


def _beta_r2_sigmas_from_returns(
    p_ret, t_ret, proxy_symbol: str, target_root: str,
) -> tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
    """Compute (beta, r2, sigma_t, sigma_p) from aligned daily log-return arrays.

    Returns (None, None, None, None) when variance is too low or β is implausible.
    Caller already validated len(p_ret) >= min_returns.
    """
    import numpy as np
    if float(np.var(t_ret)) <= 0:
        return None, None, None, None
    cov   = float(np.cov(p_ret, t_ret, ddof=1)[0][1])
    var_t = float(np.var(t_ret, ddof=1))
    beta  = cov / var_t if var_t > 0 else None
    # Annualised vol — daily σ × √252 (252 trading days/yr is the
    # convention every options platform uses).
    sqrt252 = float(np.sqrt(252.0))
    sigma_t = float(np.std(t_ret, ddof=1)) * sqrt252
    sigma_p = float(np.std(p_ret, ddof=1)) * sqrt252
    # Reject pathological β values (|β| > 5): split-day outlier or bad tick.
    if beta is not None and abs(beta) > 5.0:
        logger.warning(
            f"hedge-proxy regression: rejecting implausible β={beta:.3f} for "
            f"{proxy_symbol}→{target_root} (n={len(p_ret)}). Likely a bad "
            f"bar in the input series."
        )
        return None, None, None, None
    r  = (float(np.corrcoef(p_ret, t_ret)[0][1])
          if np.std(p_ret) > 0 and np.std(t_ret) > 0 else 0.0)
    r2 = max(0.0, min(1.0, r * r))
    return beta, r2, sigma_t, sigma_p
