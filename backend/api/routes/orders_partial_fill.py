"""Lot booking, exactly once per filled quantity (#56 G6, #211).
Never imports from orders_helpers at module level.

`AlgoOrder.ledger_booked_qty` / `ledger_booked_value` record what has reached the
lot ledger. Every writer goes through `book_row_fill`, which books only the
difference, under a row lock and in the same transaction as the lot."""
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.orders")

# HELD and CANCEL_FAILED are not here: the order may still fill.
ENDED_UNFILLED = ("CANCELLED", "UNFILLED", "REJECTED")


def _target_qty(row) -> int:
    """Quantity the ledger must hold for this row now; 0 while it can still fill."""
    status = str(getattr(row, "status", "FILLED") or "")
    if status == "FILLED":
        return int(row.quantity or 0)
    if status in ENDED_UNFILLED:
        return int(getattr(row, "filled_quantity", 0) or 0)
    return 0


async def _order_opened_a_lot(session, order_id: int) -> bool:
    from sqlalchemy import select
    from backend.api.models import StrategyLot
    return (await session.execute(select(StrategyLot.id).where(
        StrategyLot.open_order_id == order_id).limit(1))).first() is not None


async def book_row_fill(session, row, record_fn=None) -> int:
    """Book the not-yet-booked part of `row`'s fill. Returns the quantity booked.
    The caller commits. A failure leaves the counter unchanged, so the next
    pass retries."""
    if not getattr(row, "strategy_id", None):
        return 0
    if str(getattr(row, "mode", "live") or "live") != "live":
        return 0
    if _target_qty(row) <= int(getattr(row, "ledger_booked_qty", 0) or 0):
        return 0
    if record_fn is None:
        from backend.api.algo.lot_ledger import record_fill as record_fn
    from backend.api.routes.orders_postback import _pb_ledger_fill_args
    row_id = row.id
    try:
        async with session.begin_nested():
            await session.refresh(row, with_for_update=True)
            booked = int(getattr(row, "ledger_booked_qty", 0) or 0)
            value = float(getattr(row, "ledger_booked_value", 0) or 0)
            target = _target_qty(row)
            delta, avg = target - booked, float(row.fill_price or 0)
            if delta <= 0 or avg <= 0:
                return 0
            # `fill_price` is the average of all fills; price only the new part.
            price = (target * avg - value) / delta
            price = round(price, 4) if price > 0 else avg
            args = {**_pb_ledger_fill_args(row), "qty": delta, "fill_price": price}
            if booked > 0:
                # A closing order must not open a lot with its later fills.
                args["is_close_intent"] = not await _order_opened_a_lot(session, row_id)
            await record_fn(session, **args)
            row.ledger_booked_qty = target
            row.ledger_booked_value = value + delta * price
        return delta
    except Exception as e:
        logger.warning(f"[LEDGER] lot write failed for order #{row_id}: {e}")
        return 0


def _chase_wide_filled(row, truth) -> int:
    """Filled quantity of the whole order. The broker reports only its current
    order; a chased row's replacement was sized at what was left, so the total
    is row quantity minus what that order still had unfilled."""
    own = int(truth.filled_quantity or 0)
    recorded = int(getattr(row, "filled_quantity", 0) or 0)
    qty = int(row.quantity or 0)
    order_qty = int(getattr(truth, "order_quantity", 0) or 0)
    if getattr(row, "superseded_broker_order_ids_json", None) and 0 < order_qty <= qty:
        own = max(own, qty - (order_qty - own))
    total = max(recorded, own)
    return min(total, qty) if qty else total


async def book_partial_fill(_s, row, truth) -> None:
    """#56 G6: a part-filled order that ended CANCELLED/UNFILLED/REJECTED still
    moved the position. Record the broker's filled quantity (never lowering a
    recorded one) and book whatever the ledger does not hold yet."""
    recorded = int(getattr(row, "filled_quantity", 0) or 0)
    total = _chase_wide_filled(row, truth)
    if total <= 0:
        return
    avg = float(truth.average_price or 0)
    if total > recorded:
        if avg:
            prior = float(row.fill_price or 0)
            chased = bool(getattr(row, "superseded_broker_order_ids_json", None))
            if chased and prior and recorded:
                avg = (recorded * prior + (total - recorded) * avg) / total
            row.fill_price = avg
        row.filled_quantity = total
    elif avg and not row.fill_price:
        row.fill_price = avg
    await _s.commit()
    await book_row_fill(_s, row)
    await _s.commit()


async def book_if_already_ended(_s, row, truth) -> None:
    """The broker read matches what the row already says, but an earlier writer
    may have ended it without booking its fill (#211)."""
    if row.status in ENDED_UNFILLED and truth.algo_status != "FILLED" and truth.filled_quantity:
        await book_partial_fill(_s, row, truth)


async def settle_ended_orders(row_ids: "list[int]", broker_order_id: "str | None" = None) -> None:
    """After an operator or agent cancel: read the broker's fill count for the
    cancelled rows and book it. Best effort; the sweep retries the booking."""
    if not (row_ids or broker_order_id):
        return
    try:
        from sqlalchemy import or_, select
        from backend.api.cache import invalidate
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        from backend.api.routes.orders_helpers import (
            _broker_order_snapshot, get_broker_order_truth,
        )
        wanted = [AlgoOrder.id.in_(row_ids)]
        if broker_order_id:  # `== None` would match every row without an id
            wanted.append(AlgoOrder.broker_order_id == broker_order_id)
        async with async_session() as s:
            rows = (await s.execute(select(AlgoOrder).where(
                or_(*wanted), AlgoOrder.mode == "live",
                AlgoOrder.strategy_id.is_not(None),
                AlgoOrder.status.in_(ENDED_UNFILLED),
            ))).scalars().all()
            if not rows:
                return
            invalidate("orders")
            snapshot = await _broker_order_snapshot()
            for row in rows:
                truth = await get_broker_order_truth(row.broker_order_id, snapshot)
                await book_partial_fill(s, row, truth)
    except Exception as e:
        logger.warning(f"[LEDGER] settle after cancel failed for {row_ids}: {e}")


async def sweep_unbooked_fills(limit: int = 50) -> int:
    """Book ended live rows whose recorded fill is ahead of the ledger: any
    writer that ended a row without booking, and any failed booking.
    Never raises: the order-poll cycle it runs in must carry on."""
    try:
        return await _sweep_rows(limit)
    except Exception as e:
        logger.warning(f"[LEDGER] unbooked-fill sweep failed: {e}")
        return 0


async def _sweep_rows(limit: int) -> int:
    from sqlalchemy import and_, or_, select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    booked = AlgoOrder.ledger_booked_qty
    async with async_session() as s:
        rows = (await s.execute(select(AlgoOrder).where(
            AlgoOrder.mode == "live", AlgoOrder.strategy_id.is_not(None),
            AlgoOrder.fill_price > 0,
            or_(and_(AlgoOrder.status == "FILLED", booked < AlgoOrder.quantity),
                and_(AlgoOrder.status.in_(ENDED_UNFILLED),
                     booked < AlgoOrder.filled_quantity)),
        ).limit(limit))).scalars().all()
        done = 0
        for row in rows:
            if await book_row_fill(s, row):
                done += 1
            await s.commit()
    return done
