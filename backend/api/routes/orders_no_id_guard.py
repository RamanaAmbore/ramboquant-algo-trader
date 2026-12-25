"""Guards for the no-broker-id reject path (#56 G1).

A live row has no broker id from its seed until the place call returns and
`_ticket_seed_broker_order_id` writes it. REJECTED is final, so the active-chases
reconcile must not judge a row while its placement may still be in flight, for a
HALT-deferred take-profit row (no id by design), or when the broker book already
holds the order under the row's tag. Unknown (book unreadable) never rejects.
This module never imports from orders.
"""
import asyncio
from datetime import datetime, timezone

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.orders")

NO_ID_GRACE_S = 180
_DEFERRED_MARKERS = ("[HALT] TP arm deferred", "[HALT] TP retry claimed")


def no_id_row_must_wait(r) -> bool:
    """True when the row is too young, or a HALT-deferred TP row."""
    detail = r.detail or ""
    if any(m in detail for m in _DEFERRED_MARKERS):
        return True
    ts = getattr(r, "created_at", None)
    if ts is None:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - ts).total_seconds() < NO_ID_GRACE_S


async def _fetch_book():
    from backend.api.cache import get_or_fetch
    from backend.api.routes.orders_helpers import _ORDERS_TTL, _fetch_orders
    return await asyncio.wait_for(
        get_or_fetch("orders", _fetch_orders, ttl_seconds=_ORDERS_TTL), timeout=10.0)


async def find_order_id_by_tag(r) -> "tuple[bool, str | None]":
    """(book_available, broker_order_id). Match is the ticket tag `rq-<row id>`
    plus symbol and side, so a neighbouring row id never matches."""
    try:
        resp = await _fetch_book()
    except Exception as e:
        logger.debug(f"no-id reconcile: order book unavailable: {e}")
        return False, None
    tag = f"rq-{r.id}"
    for o in (getattr(resp, "rows", None) or []):
        if (getattr(o, "tag", None) == tag
                and str(getattr(o, "tradingsymbol", "")) == str(r.symbol)
                and str(getattr(o, "transaction_type", "")).upper()
                == str(r.transaction_type).upper()
                and getattr(o, "order_id", "")):
            return True, str(o.order_id)
    return True, None
