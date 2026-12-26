"""One LP day-delta formula for /api/nav/me and the investor portal (#77)."""
from __future__ import annotations

from typing import Optional


def day_delta_vs_prior(user_id, all_events, share_now: float, prior_row) -> tuple[float, Optional[float]]:
    """(day_delta_share, day_delta_share_pct) of an LP's slice against the prior
    nav_daily row (units held as of that row's date priced at that row's NAV)."""
    from backend.api.algo.investor_units import slice_value
    user_events = [e for e in all_events if e.user_id == user_id]
    prior_val, _ = slice_value(user_events, all_events, float(prior_row.nav),
                               as_of=prior_row.as_of_date)
    delta = share_now - prior_val
    return delta, ((delta / prior_val) if prior_val else None)
