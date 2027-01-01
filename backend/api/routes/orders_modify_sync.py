"""Keep the AlgoOrder row in step with a successful broker modify (#56 G12).

A later fill books the row's quantity, so a modify that changed the broker order
must change the row too. A row under an active chase is also noted: the chase
reprices with its own size at the next replace.
"""
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.orders")

_LIVE = ("OPEN", "CANCEL_FAILED")


async def sync_row_after_modify(order_id: str, quantity=None, price=None) -> bool:
    """Best-effort; never raises. Returns True iff a row was written."""
    if quantity is None and price is None:
        return False
    try:
        from sqlalchemy import select
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        from backend.api.routes.orders_leg_checks import resting_fill, row_total_after
        query = select(AlgoOrder).where(AlgoOrder.broker_order_id == str(order_id))
        resting = None
        if quantity is not None:  # broker read before the row lock, never under it
            async with async_session() as s:
                seen = (await s.execute(query)).scalars().first()
            if seen is not None:
                resting = await resting_fill(seen, order_id)
        async with async_session() as s:
            row = (await s.execute(query.with_for_update())).scalars().first()
            if row is None or row.status not in _LIVE:
                return False
            if quantity is not None:
                total = row_total_after(row, int(quantity), resting)
                if total is not None:
                    row.quantity = total
            if price is not None:
                row.current_limit = float(price)
            from backend.api.algo.chase import is_chase_active
            if is_chase_active(row.id):
                row.detail = ((row.detail or "")[:200]
                              + " · modified while chasing: the chase reprices with its own size")
            await s.commit()
            return True
    except Exception as e:
        logger.warning(f"modify row sync failed for order {order_id}: {e}")
        return False
