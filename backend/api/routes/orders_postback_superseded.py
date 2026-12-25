"""A postback for a chase order the chase itself superseded (#56 G9).

The chase cancels its old order before placing the replacement and records the
old id in `superseded_broker_order_ids_json`. The cancel's own postback then
arrives for an id no row points at any more; it must not become an orphan row,
a fuzzy re-bind, or a false cancelled alert. Late fills on a superseded order
are counted by the chase's own cancel-confirm read and by `trade_fills`.
"""
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.orders")


async def is_superseded_order_id(session, order_id: str) -> bool:
    if not order_id:
        return False
    from sqlalchemy import select
    from backend.api.models import AlgoOrder
    hit = (await session.execute(
        select(AlgoOrder.id).where(
            AlgoOrder.superseded_broker_order_ids_json.contains(f'"{order_id}"')
        ).limit(1)
    )).first()
    if hit is not None:
        logger.info(f"postback for superseded chase order {order_id} (row #{hit[0]}) ignored")
    return hit is not None
