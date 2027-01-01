"""Fill price for a FILLED row whose COMPLETE postback carried none (#56).

Never books 0: tries the broker order truth average, then the VWAP of
`trade_fills` for the same broker order id. The row is marked estimated
(`EST_FILL_MARKER` in `detail`) so the UI can show the `*` estimate flag.
"""
from datetime import datetime, timezone

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.orders")

EST_FILL_MARKER = "[est-fill-price]"


async def _trade_fills_vwap(session, broker_order_id: str) -> "float | None":
    from sqlalchemy import select
    from backend.api.models_trade_fills import TradeFill
    rows = (await session.execute(
        select(TradeFill.quantity, TradeFill.price).where(TradeFill.order_id == str(broker_order_id))
    )).all()
    qty = sum(int(q or 0) for q, _ in rows)
    if qty <= 0:
        return None
    return sum(int(q or 0) * float(p or 0) for q, p in rows) / qty


async def estimate_missing_fill_price(session, row) -> bool:
    """Set fill_price/filled_at on `row` from broker truth or trade_fills.
    True when a positive price was found; False leaves the row untouched.
    A row holding only an earlier partial's price (#211) keeps it when nothing
    better is found, and is marked estimated either way."""
    from backend.api.routes.orders_partial_fill import chased_price, stale_price
    px = None
    try:
        from backend.api.routes.orders_helpers import get_broker_order_truth
        truth = await get_broker_order_truth(row.broker_order_id)
        if truth.available and truth.average_price:
            px = float(truth.average_price)
    except Exception as e:
        logger.debug(f"estimate_missing_fill_price truth read failed: {e}")
    if not px:
        try:
            px = await _trade_fills_vwap(session, row.broker_order_id)
        except Exception as e:
            logger.debug(f"estimate_missing_fill_price trade_fills read failed: {e}")
    if px and px > 0:
        row.fill_price = chased_price(row, float(px), row._stale_prior) if stale_price(row) else float(px)
    elif not stale_price(row):
        return False
    row.filled_at = datetime.now(timezone.utc)
    row.detail = f"{row.detail or ''} {EST_FILL_MARKER}".strip()[:500]
    return True


async def estimate_priceless_fills(session, rows: list) -> list:
    """Estimate the price for each priceless FILLED row; return the rows
    that got one (the caller books their ledger entry), committed."""
    got = [r for r in rows if await estimate_missing_fill_price(session, r)]
    if rows:
        await session.commit()
    return got
