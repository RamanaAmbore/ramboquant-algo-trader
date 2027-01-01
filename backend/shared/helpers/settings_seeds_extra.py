"""Seeds for settings that were read in code but never seeded (CFG-09).
Tuple shape matches SEEDS in settings.py."""

from backend.shared.helpers.cadence import SETTLED_OFFSET_MIN

EXTRA_SEEDS: list[tuple] = [
    ("preflight", "preflight.margin_blocks_placement", "bool", False,
     "Margin shortfall blocks order placement (True) vs. advisory only "
     "(False, default).",
     None, None),
    ("hold",        "hold.agent_close_auto_release_poll_seconds", "int", 30,
     "Cadence (seconds) of the auto-release poll for held agent closes.",
     "s", {"min": 5, "max": 600, "step": 5}),
    ("market_lifecycle", "market_lifecycle.settled_offset_min", "int", SETTLED_OFFSET_MIN,
     "Minutes after a segment close before the close_settled event fires.",
     "min", {"min": 1, "max": 120, "step": 1}),
    ("orders",      "orders.order_poll_seconds", "int", 300,
     "Cadence (seconds) of the live-order status poll sweep. Default "
     "equals the performance refresh cadence (5 min x 60).",
     "s", {"min": 60, "max": 3600, "step": 30}),
]
