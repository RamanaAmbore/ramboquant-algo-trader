"""Quantity-unit-aware row pick for the postback fallback match (#56).

`AlgoOrder.quantity` is in contracts. A Kite MCX/NCO postback carries the order
quantity in LOTS (the wire unit; see `translate_qty`), so a raw `quantity == qty`
compare never matched a commodity row (or matched the wrong one). For a Kite
postback a commodity row is matched on `qty * lot_size`; other brokers keep the
tolerant "either unit" match because their MCX wire unit is not assumed here.
"""
from backend.shared.exchanges import is_commodity_exchange
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.orders")


async def _row_matches_qty(row, qty: int, broker_id: str) -> bool:
    if not is_commodity_exchange(row.exchange or ""):
        return int(row.quantity or 0) == qty
    try:
        from backend.brokers.adapters.kite import get_lot_size
        lot = int(await get_lot_size(row.exchange, row.symbol) or 0)
    except Exception as e:
        logger.debug(f"fallback qty lot lookup failed: {e}")
        lot = 0
    if lot <= 0:
        return False   # unknown lot size: never guess a commodity match
    if int(row.quantity or 0) == qty * lot:
        return True
    return broker_id != "kite" and int(row.quantity or 0) == qty


async def pick_fallback_row(session, where: list, qty, broker_id: str):
    """Newest candidate row whose quantity matches `qty` in the right unit."""
    from sqlalchemy import select
    from backend.api.models import AlgoOrder
    try:
        q = int(qty or 0)
    except (TypeError, ValueError):
        q = 0
    rows = (await session.execute(
        select(AlgoOrder).where(*where).order_by(AlgoOrder.id.desc()).limit(20)
    )).scalars().all()
    if q <= 0:
        return rows[0] if rows else None
    for r in rows:
        if await _row_matches_qty(r, q, broker_id):
            return r
    return None
