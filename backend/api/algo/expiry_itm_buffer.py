"""ITM buffer for the expiry close decision (#117, MCX expiry audit G7).

A leg slightly out of the money near the close can settle in the money. So
a leg whose spot is within a band BEYOND the strike on the out-of-the-money
side is classified `ITM+buffer` and flagged for close like an ITM leg.

  diff_pct = how far in the money the leg is, as % of strike
             (CE: spot - strike, PE: strike - spot; negative = out of the money)

  diff_pct >  ntm band          ITM
  0 < diff_pct <= ntm band      NTM         (unchanged)
  -buffer <= diff_pct <= 0      ITM+buffer  (new; edge inclusive)
  -0.5 < diff_pct < -buffer     ATM         (only when buffer < 0.5; label only)
  otherwise                     OTM

The band is `expiry.itm_buffer_pct` (percent of strike, default 0.5), with a
per-underlying override map `expiry.itm_buffer_pct_overrides` (JSON, e.g.
`{"GOLD": 0.3, "NIFTY": 0.25}`). 0 turns the buffer off (the old ladder).
The default equals the old ATM band, so it adds no new price range: the legs
that used to read ATM (at or just past the strike, not closed) now close.

Applies to MCX and NFO classification alike. Netting stays MCX only. A
buffer leg's settlement fate is uncertain, exactly like an NTM leg, so it
follows the NTM netting rule: it nets only against its own mirror contract,
never against a different strike or a future. Otherwise an out-of-the-money
buffer leg could cancel a real ITM leg and leave it open to devolve.
"""

from __future__ import annotations

import json

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

ITM_BUFFER = "ITM+buffer"
DEFAULT_BUFFER_PCT = 0.5
MAX_BUFFER_PCT = 5.0
_ATM_BAND_PCT = 0.5

# Moneyness labels flagged for close (NFO) or entered into netting (MCX).
CLOSE_MONEYNESS = ("ITM", "NTM", ITM_BUFFER)
# Labels whose settlement fate is uncertain: mirror-contract netting only.
UNCERTAIN_MONEYNESS = ("NTM", ITM_BUFFER)


def _clamp(value) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v:  # NaN
        return None
    return max(0.0, min(MAX_BUFFER_PCT, v))


def buffer_pct_for(underlying: str | None) -> float:
    """Buffer (% of strike) for `underlying`: the override when one is set
    and valid, else the global setting, else the default. Never raises.

    A failed read is logged and fails toward closing: an unreadable global
    setting leaves the default band ON (never 0 = off), and an unreadable
    override map keeps the global band already read."""
    base = DEFAULT_BUFFER_PCT
    try:
        from backend.shared.helpers.settings import get_float, get_string
        got = _clamp(get_float("expiry.itm_buffer_pct", DEFAULT_BUFFER_PCT))
        base = DEFAULT_BUFFER_PCT if got is None else got
        raw = (get_string("expiry.itm_buffer_pct_overrides", "") or "").strip()
        if raw and underlying:
            table = json.loads(raw)
            if isinstance(table, dict):
                for key, value in table.items():
                    if str(key).strip().upper() == str(underlying).strip().upper():
                        got = _clamp(value)
                        if got is not None:
                            return got
    except Exception as exc:
        logger.warning(
            "[EXPIRY-ITM-BUFFER] buffer setting unreadable for %s (%s: %s); "
            "closing with the %.2f%% band", underlying, type(exc).__name__, exc, base)
    return base


def label_boundaries(strike: float, option_type: str, ntm_band_pct: float,
                     buffer_pct: float) -> tuple[float, float, float]:
    """Underlying prices at which `classify_diff_pct` changes a leg's
    netting treatment: ITM/NTM, NTM/buffer (the strike), buffer/out."""
    side = -1.0 if str(option_type or "").upper() == "PE" else 1.0
    return tuple(strike * (1.0 + side * pct / 100.0)
                 for pct in (ntm_band_pct, 0.0, -buffer_pct))


def classify_diff_pct(diff_pct: float, ntm_band_pct: float, buffer_pct: float) -> str:
    """Moneyness label for a leg `diff_pct` percent in the money."""
    if diff_pct > ntm_band_pct:
        return "ITM"
    if diff_pct > 0:
        return "NTM"
    if buffer_pct > 0 and diff_pct >= -buffer_pct:
        return ITM_BUFFER
    if abs(diff_pct) < _ATM_BAND_PCT:
        return "ATM"
    return "OTM"
