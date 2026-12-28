"""Market-hours gate for releasing a HELD order (GAP-15)."""
from __future__ import annotations

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


async def closed_exchange_reason(exchange: str, symbol: str | None = None) -> str | None:
    """Reason string when `exchange` is closed now, else None.

    Releasing while closed flipped the row to OPEN, cleared the hold and
    left no broker order (chase_order returns FAILED "closed" without
    touching the row), so a close order was resumed hours late at the next
    open. Refusing keeps the row HELD; the release sweep or the operator
    retries once the exchange opens, and the normal position and price
    re-validation then runs against that fresh state. Fails open on an
    internal error (the pre-existing behaviour), never blocks on doubt."""
    try:
        from backend.api.algo.agent_engine import (
            _build_now_ctx, _prewarm_special_sessions_for_exchange, _symbol_exchange_open,
        )
        await _prewarm_special_sessions_for_exchange(exchange)
        if _symbol_exchange_open(exchange, _build_now_ctx(), symbol):
            return None
        return f"{exchange} is closed; the order stays HELD until it opens"
    except Exception as e:  # noqa: BLE001 - gate must never be the failure
        logger.warning("[RELEASE] market gate unavailable for %s: %s", exchange, e)
        return None
