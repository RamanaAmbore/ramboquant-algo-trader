"""Poll intervals and cache TTLs that several modules (and the frontend pollers) must
agree on (#99). Change a number here only; `test_cadence_mirrors_pinned_2026_12_26.py`
lists what else mirrors it."""

POSITIONS_TTL_S = 30             # positions route cache
HOLDINGS_TTL_S = 30              # holdings route cache
FUNDS_TTL_S = 30                 # funds route cache
ORDERS_TTL_S = 15                # order book cache
STRATEGY_ANALYTICS_TTL_S = 5     # matches the seeded pulse.tick_interval_ms
SETTLED_OFFSET_MIN = 15          # close -> close_settled
HEDGE_GUARD_TIMEOUT_S = 8        # hedge close-guard check before an order is let through
