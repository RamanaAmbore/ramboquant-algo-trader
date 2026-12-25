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
        async with async_session() as s:
            row = (await s.execute(
                select(AlgoOrder).where(AlgoOrder.broker_order_id == str(order_id))
                .with_for_update()
            )).scalars().first()
            if row is None or row.status not in _LIVE:
                return False
            if quantity is not None and int(quantity) > int(row.filled_quantity or 0):
                row.quantity = int(quantity)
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
