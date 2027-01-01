"""Order checks shared by the ticket and the basket (#192).

The basket takes the reason as a string so one refused leg never aborts the rest.
"""
from __future__ import annotations

from litestar.exceptions import HTTPException

from backend.shared.exchanges import FO_EXCHANGES, is_commodity_exchange
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.order_limits import FO_FAT_FINGER_LOT_CAP, MCX_MAX_LOTS

logger = get_logger(__name__)


def lot_cap_breached(exchange: str, lots: int, is_close: bool) -> int | None:
    """The lot cap this F&O order exceeds, else None. One rule for ticket, basket
    and modify; `is_close` must be the server-verified value, never the claim."""
    if is_close or exchange not in FO_EXCHANGES:
        return None
    cap = MCX_MAX_LOTS if is_commodity_exchange(exchange) else FO_FAT_FINGER_LOT_CAP
    return cap if lots > cap else None


def breaker_refusal(account: str, sym: str, side: str, qty: int) -> str | None:
    """Reason when this order has been rejected too often in the last hour."""
    from backend.api.routes import orders_helpers as oh
    key = oh._rejection_key(account, sym, side, qty)
    count = oh._rejection_count(key)
    if count < oh._REJECTION_THRESHOLD:
        return None
    oh._maybe_send_breaker_alert(key, account, sym, side, qty,
                                 f"{count} rejections in last hour")
    logger.warning(f"[BREAKER] BLOCKED — {key} has {count} rejections in last hour")
    # #33: signed-in response, real id; the audit copy is masked (audit.py).
    return (f"Circuit breaker: {oh._REJECTION_THRESHOLD}+ rejections "
            f"in the last hour for {sym} {side} {qty} on {account}. "
            "Further attempts blocked until the breaker resets. "
            "Check margin / segment scope, then wait or reset.")


def note_rejection(account: str, sym: str, side: str, qty: int, reason) -> None:
    """Count one rejection towards the breaker. A chase confirm timeout is not one."""
    from backend.api.routes import orders_helpers as oh
    if isinstance(reason, oh.ChaseConfirmTimeout):
        return
    key = oh._rejection_key(account, sym, side, qty)
    if oh._record_rejection(key) >= oh._REJECTION_THRESHOLD:
        oh._maybe_send_breaker_alert(key, account, sym, side, qty, str(reason)[:200])


def clear_breaker(account: str, sym: str, side: str, qty: int) -> None:
    from backend.api.routes import orders_helpers as oh
    oh._clear_rejections(oh._rejection_key(account, sym, side, qty))


async def leg_refusal(leg, mode: str, account: str, exchange: str, sym: str,
                      side: str, qty: int, running: dict | None = None) -> str | None:
    """Breaker (live) and strategy capacity cap for one basket leg. `running`
    carries the notional already accepted per strategy across the whole request."""
    if mode == "live":
        tripped = breaker_refusal(account, sym, side, qty)
        if tripped:
            return tripped
    if not leg.strategy_id:
        return None
    from backend.api.routes import orders_place
    try:
        await orders_place._enforce_capacity_guard(
            strategy_id=int(leg.strategy_id), account=account, tradingsymbol=sym,
            exchange=exchange, side_kite=side, quantity=qty,
            price_hint=float(leg.price) if leg.price else None, running=running)
    except HTTPException as e:
        return str(e.detail)
    except Exception as e:
        logger.warning(f"capacity check failed for {sym}: {e}")
        return "Could not check the strategy capacity cap — order NOT placed. Please retry."
    return None


async def _modify_row(order_id: str):
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        rows = (await s.execute(select(AlgoOrder).where(
            AlgoOrder.broker_order_id == str(order_id)))).scalars().all()
    return rows[0] if rows else None


async def _close_verdict(row, side: str, new_qty: int) -> tuple[bool, str | None]:
    """(position was read, reason). Read and backed: (True, None)."""
    from backend.api.routes import orders_place
    net = await orders_place._fetch_net_position_qty(
        row.symbol, row.exchange, row.account, product=row.product, force_refresh=True)
    if net is None:
        return False, None
    if new_qty - int(row.filled_quantity or 0) <= (-net if side == "BUY" else net):
        return True, None
    return True, (f"{row.symbol}: the position is now {int(net)}, so {side} {new_qty} "
                  "is not a close. Order not modified.")


async def _modify_capacity(row, side: str, added: int, price) -> str | None:
    if not row.strategy_id:
        return None
    from backend.api.routes import orders_place
    try:
        await orders_place._enforce_capacity_guard(
            strategy_id=int(row.strategy_id), account=row.account,
            tradingsymbol=row.symbol, exchange=row.exchange, side_kite=side,
            quantity=added, price_hint=float(price or row.initial_price or 0) or None)
    except HTTPException as e:
        return str(e.detail)
    return None


def _is_capped_row(row) -> bool:
    return row is not None and (row.mode or "").lower() == "live" and row.exchange in FO_EXCHANGES


async def modify_refusal(order_id: str, new_qty: int, price=None) -> str | None:
    """Reason to refuse a modify that raises a live order's size (#192).

    `new_qty` and the row are in contracts. The caps apply to the new total; a
    close is exempt only when the position read now still backs what is left."""
    try:
        row = await _modify_row(order_id)
    except Exception as e:
        logger.warning(f"size check could not read order {order_id}: {e}")
        return "Could not check the size cap — order not modified. Please retry."
    if not _is_capped_row(row):
        return None
    old = int(row.quantity or 0)
    if old and new_qty <= old:
        return None
    from backend.brokers.adapters.kite import get_lot_size
    lot = int(await get_lot_size(row.exchange, row.symbol) or 0)
    if lot <= 0:
        return f"Lot size for {row.symbol} is unavailable — order not modified."
    side = (row.transaction_type or "").upper()
    if (row.intent or "").lower() == "close":
        read, why = await _close_verdict(row, side, new_qty)
        if read:
            return why
    cap = lot_cap_breached(row.exchange, new_qty // lot, False)
    if cap:
        return (f"{new_qty // lot} lots exceeds the {cap}-lot safety cap "
                f"(lot_size={lot}). Order not modified.")
    return await _modify_capacity(row, side, new_qty - old, price)
