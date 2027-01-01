"""Expiry-close hold auto-release policy (#112, MCX expiry audit G2).

The hold an expiry auto-close stages before its chase starts gives the
operator time to release or cancel the HELD row by hand. Admin decision
2026-12-26: cycle 1 holds `expiry.close_hold_minutes` (default 30, clamped
0..60); cycle 2 holds `expiry.cycle2_hold_minutes` (default 10). When nothing
is done the row auto-releases and the cycle's chase starts. The deadline is
still clamped before the exchange close by
`order_hold._resolve_hold_auto_release_at` (the cycle's chase tier), and a
cycle 1 hold staged late is cut so its chase ends before cycle 2's fresh scan
(`expiry_cycles.cycle_release_policy`).
"""

from __future__ import annotations

DEFAULT_HOLD_MINUTES = 30
MAX_HOLD_MINUTES = 60  # upper bound of the setting; the cycle schedule check owns the fit

EXPIRY_HOLD_RELEASE_POLICY: dict = {"after_min": DEFAULT_HOLD_MINUTES, "floor_tier": "high"}


def expiry_hold_release_policy() -> dict:
    """The policy passed to `ExpiryEngine.close_positions`: the default with
    `after_min` read from `expiry.close_hold_minutes` (clamped 0..60; 0 means
    release on the next sweep). Falls back to the default when settings fail."""
    try:
        from backend.shared.helpers.settings import get_float
        minutes = get_float("expiry.close_hold_minutes", float(DEFAULT_HOLD_MINUTES))
    except Exception:
        minutes = DEFAULT_HOLD_MINUTES
    if not (0 <= minutes <= MAX_HOLD_MINUTES):
        minutes = DEFAULT_HOLD_MINUTES
    return {**EXPIRY_HOLD_RELEASE_POLICY, "after_min": minutes}


async def expiry_may_place(agent_id, pos, txn: str, release_policy, terms) -> bool:
    """False when `close_positions` would not stage or place this leg, so a
    profit-booking order must not be cancelled for it (#224 takeover)."""
    from backend.api.algo.order_hold_gate import expiry_close_held
    if not expiry_close_held():
        return True
    if agent_id is None or terms() is None:
        return False
    from backend.api.algo.actions_live import _al_agent_close_recently_cancelled_this_session
    return not await _al_agent_close_recently_cancelled_this_session(
        agent_id, pos.account, pos.tradingsymbol, pos.exchange, txn, operator_only=True,
        product=pos.product, since=(release_policy or {}).get("cycle_start"))
