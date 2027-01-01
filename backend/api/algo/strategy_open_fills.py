"""Open notional the lot ledger does not hold yet (#192)."""
from __future__ import annotations

from sqlalchemy import func, select

from backend.api.algo.lot_ledger import detect_close_intent
from backend.api.models import AlgoOrder, StrategyLot
from backend.shared.order_limits import ALGO_ORDER_TERMINAL_STATUSES

# CANCEL_FAILED is terminal for queries, but the order may still be resting.
_ENDED = tuple(ALGO_ORDER_TERMINAL_STATUSES - {"CANCEL_FAILED"})


async def unbooked_fill_notional(session, strategy_id: int) -> float:
    """Notional of fills on still-open live orders that have no lot yet (#192).

    A lot is written when an order fills completely, so a resting part-filled
    order is invisible to the lot sum. Closing orders add no exposure."""
    rows = (await session.execute(select(AlgoOrder).where(
        AlgoOrder.strategy_id == int(strategy_id),
        AlgoOrder.mode == "live",
        AlgoOrder.status.not_in(_ENDED),
        AlgoOrder.filled_quantity > 0,
    ))).scalars().all()
    total = 0.0
    for row in rows:
        intent = (row.intent or "").lower()
        if intent == "close" or (not intent and await detect_close_intent(
                session, strategy_id=strategy_id, account=row.account,
                symbol=row.symbol, side_kite=row.transaction_type)):
            continue
        booked = (await session.execute(select(
            func.coalesce(func.sum(StrategyLot.qty), 0)
        ).where(StrategyLot.open_order_id == row.id))).scalar_one()
        price = row.fill_price or row.current_limit or row.initial_price or 0
        total += max(0, int(row.filled_quantity) - int(booked)) * float(price)
    return total
