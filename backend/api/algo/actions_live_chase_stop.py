"""Stop the whole chase behind an agent cancel, not only the order now resting (#192).

A chase cancels and re-places, so a broker order id can be stale by the time it
is cancelled. The row-id kill survives the swap. Best effort: a database failure
never stops the broker cancel.
"""
from __future__ import annotations

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


async def _rows(*where) -> list:
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    try:
        async with async_session() as s:
            return list((await s.execute(select(
                AlgoOrder.id, AlgoOrder.symbol, AlgoOrder.transaction_type,
            ).where(*where))).all())
    except Exception as e:
        logger.warning(f"[LIVE] chase lookup for cancel failed: {e}")
        return []


async def stop_chase_for_order(order_id: str) -> None:
    from backend.api.algo.chase import mark_order_killed
    from backend.api.models import AlgoOrder
    # The chase may have replaced this id already; the row remembers old ids.
    for row in await _rows(
        (AlgoOrder.broker_order_id == order_id)
        | AlgoOrder.superseded_broker_order_ids_json.contains(f'"{order_id}"')
    ):
        mark_order_killed(row.id)


async def stop_account_chases(account: str, symbol: "str | None" = None,
                              side: "str | None" = None) -> None:
    """Every running chase in scope, including one between two broker orders."""
    from backend.api.algo.chase import is_chase_active, mark_order_killed
    from backend.api.models import AlgoOrder
    for row in await _rows(AlgoOrder.account == account, AlgoOrder.mode == "live",
                           AlgoOrder.status.in_(("OPEN", "CANCEL_FAILED"))):
        if symbol and str(row.symbol or "").upper() != symbol.upper():
            continue
        if side and str(row.transaction_type or "").upper() != side.upper():
            continue
        if is_chase_active(row.id):
            mark_order_killed(row.id)
