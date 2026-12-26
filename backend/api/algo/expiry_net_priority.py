"""Netting priority for expiry-day option legs (#124, MCX expiry audit G16).

`ExpiryEngine._net_commodity_group` used to walk options, and pick option
partners, by |theta| DESC. Theta is near zero deep in the money and largest
near the money, so the deep ITM legs were netted LAST and could be the ones
left to close. The order is now moneyness depth DESC: the deepest ITM legs
are netted first and the residual left to close is the shallower set.

Depth is the intrinsic depth normalised by strike, so legs of different
underlyings and price levels compare: CE (spot - strike) / strike, PE
(strike - spot) / strike. Long and short legs use the same depth (sign of the
position is ignored). An OTM leg has a negative depth and sorts after every
ITM leg; a leg with no spot or strike sorts last. Ties break on |theta| DESC,
then |quantity| DESC. Which pairs are VALID (the 4 option-option rules, the 4
futures offsets, the devolvement-future rule, the NTM exclusion) is unchanged.
"""

from __future__ import annotations

_UNKNOWN_DEPTH = -1e18


def itm_depth(opt) -> float:
    """Signed ITM depth as a fraction of strike (positive = in the money)."""
    try:
        spot, strike = float(opt.underlying_ltp or 0.0), float(opt.strike or 0.0)
    except (TypeError, ValueError):
        return _UNKNOWN_DEPTH
    if spot <= 0 or strike <= 0:
        return _UNKNOWN_DEPTH
    diff = spot - strike
    if str(opt.instrument_type or "").upper() == "PE":
        diff = -diff
    return diff / strike


def net_priority(opt, qty: "int | None" = None) -> "tuple[float, float, int]":
    """Sort key, larger first: (ITM depth, |theta|, |qty|). `qty` is the leg's
    remaining quantity when the caller tracks it, else the position quantity."""
    q = opt.quantity if qty is None else qty
    return (itm_depth(opt), abs(opt.theta or 0.0), abs(int(q or 0)))
