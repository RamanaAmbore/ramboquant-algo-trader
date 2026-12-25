"""Partial-fill booking for orders that end without a full fill (#56 G6).
Never imports from orders_helpers at module level."""
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.orders")


async def book_partial_fill(_s, row, truth) -> None:
    """#56 G6: a part-filled order that ended CANCELLED/UNFILLED/REJECTED still
    moved the position. Write the broker's filled quantity (never lowering a
    recorded one) and book only the not-yet-recorded delta in the lot ledger."""
    delta = int(truth.filled_quantity or 0) - int(row.filled_quantity or 0)
    if delta <= 0:
        return
    row.filled_quantity = int(truth.filled_quantity)
    if truth.average_price and not row.fill_price:
        row.fill_price = float(truth.average_price)
    await _s.commit()
    if not (row.strategy_id and row.fill_price):
        return
    from backend.api.algo.lot_ledger import record_fill
    from backend.api.routes.orders_postback import _pb_ledger_fill_args
    try:
        await record_fill(_s, **{**_pb_ledger_fill_args(row), "qty": delta})
        await _s.commit()
    except Exception as e:
        logger.warning(f"[ORDER-TRUTH] partial-fill ledger write failed for #{row.id}: {e}")
