"""Expiry-close hold auto-release policy (#112, MCX expiry audit G2).

The hold an expiry auto-close stages before its chase starts used to last 15
minutes, in phase with the agent's 15 minute cooldown: a 60 minute pre-close
window gave about two chases. The hold is now short (`expiry.close_hold_minutes`,
default 3), so each agent fire (T-60/-45/-30/-15) gets its own chase a few
minutes later. The operator can still release or cancel a HELD row by hand in
that time; the deadline stays clamped before the exchange close by
`order_hold._resolve_hold_auto_release_at` (floor tier "high").
"""

from __future__ import annotations

DEFAULT_HOLD_MINUTES = 3
MAX_HOLD_MINUTES = 15  # never longer than the agent cooldown it must fit inside

EXPIRY_HOLD_RELEASE_POLICY: dict = {"after_min": DEFAULT_HOLD_MINUTES, "floor_tier": "high"}


def expiry_hold_release_policy() -> dict:
    """The policy passed to `ExpiryEngine.close_positions`: the default with
    `after_min` read from `expiry.close_hold_minutes` (clamped 0..15; 0 means
    release on the next sweep). Falls back to the default when settings fail."""
    minutes: float = DEFAULT_HOLD_MINUTES
    try:
        from backend.shared.helpers.settings import get_float
        minutes = get_float("expiry.close_hold_minutes", float(DEFAULT_HOLD_MINUTES))
    except Exception:
        pass
    if not (0 <= minutes <= MAX_HOLD_MINUTES):
        minutes = DEFAULT_HOLD_MINUTES
    return {**EXPIRY_HOLD_RELEASE_POLICY, "after_min": minutes}
