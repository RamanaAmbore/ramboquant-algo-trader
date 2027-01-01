"""Order-size caps and order-status vocabularies: the single backend home.

Exported to the frontend through `frontend/src/lib/generated/exchanges.json`
(`scripts/generate_exchange_artifacts.py`), so the ticket, the Derivatives
page and the LogPanel read the same values the backend enforces (#45).
Pure data, no imports: safe for scripts and the frontend generator.
"""

# Shared F&O quantity-safety caps (2026-09-27 audit). /ticket, /basket and
# preflight all read these.
MCX_MAX_LOTS = 20
FO_FAT_FINGER_LOT_CAP = 5

# Full terminal vocabulary for AlgoOrder.status (informational/query use).
ALGO_ORDER_TERMINAL_STATUSES: frozenset[str] = frozenset({
    "FILLED", "CANCELLED", "REJECTED", "UNFILLED", "CANCEL_FAILED",
})

# Narrow subset from which NO further status write may be accepted (see the
# long rationale kept in backend/api/models.py next to the re-export).
ALGO_ORDER_FINAL_STATUSES: frozenset[str] = frozenset({"FILLED", "REJECTED"})

# Broker (Kite-style) order-book statuses that mean "done".
BROKER_TERMINAL_STATUSES: frozenset[str] = frozenset({
    "COMPLETE", "CANCELLED", "CANCELLED AMO", "REJECTED", "EXPIRED",
})

# Broker order-book status -> AlgoOrder status for a finished order (#73).
BROKER_TO_ALGO_STATUS: dict[str, str] = {
    "COMPLETE": "FILLED", "CANCELLED": "CANCELLED", "CANCELLED AMO": "CANCELLED",
    "REJECTED": "REJECTED", "EXPIRED": "UNFILLED",
}

# What a display surface treats as "this order is finished": the union.
ORDER_TERMINAL_STATUSES: frozenset[str] = (
    ALGO_ORDER_TERMINAL_STATUSES | BROKER_TERMINAL_STATUSES
)
