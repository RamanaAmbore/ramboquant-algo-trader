"""Stop a working order and prove it is gone, before anything replaces it.

Shared by the takeover of a profit-booking order (#224) and by modify as
cancel plus new order (#227). Fail closed: anything unknown raises
`Unconfirmed` and the caller places nothing.
"""
import asyncio
from dataclasses import dataclass

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.order_limits import BROKER_TERMINAL_STATUSES

logger = get_logger(__name__)

CHASE_STOP_WAIT_S = 45.0   # floor; see `_chase_stop_wait`
_POLL_S = 0.5


class Unconfirmed(Exception):
    """The order's fate or its filled quantity could not be established."""


@dataclass
class Stopped:
    row: object              # fresh copy, read after the chase ended
    order_id: str            # the broker order confirmed gone ("" = none was placed)
    status: str              # its broker status
    newly: int               # contracts filled since `before` was read
    filled: int              # the row's total filled contracts


async def broker_order(account: str, order_id: str) -> "dict | None":
    """One fresh broker order, or None when it cannot be read."""
    from backend.api.algo import chase
    try:
        snap = await chase._run(chase._order_status, account, str(order_id))
    except Exception as e:
        logger.warning(f"order {order_id}: status read failed: {e}")
        return None
    return snap if (snap or {}).get("status") else None


def is_terminal(snap: "dict | None") -> bool:
    status = str((snap or {}).get("status", "")).upper()
    # Kite has variants such as "CANCELLED AMO".
    return status in BROKER_TERMINAL_STATUSES or status.startswith(("CANCELLED", "CANCELED"))


def contracts(exchange: str, symbol: str, account: str, raw) -> int:
    """A broker quantity in contracts. Raises when it cannot be translated."""
    from backend.api.routes.orders_leg_checks import to_contracts
    qty = to_contracts(exchange, symbol, account, raw)
    if qty is None:
        raise Unconfirmed(f"lot size for {symbol} is not loaded, fills cannot be counted")
    return qty


async def cancel_and_confirm(account: str, order_id: str, exchange: str = "",
                             variety: str = "regular") -> dict:
    """Cancel one broker order and return its final state."""
    from backend.api.algo import chase
    chase.mark_killed(str(order_id))
    snap = await broker_order(account, order_id)
    if not is_terminal(snap):
        try:
            await chase._run(chase._cancel_order, account, str(order_id), variety, exchange)
        except Exception as e:
            logger.warning(f"order {order_id}: cancel failed: {e}")
        for attempt in range(chase._CH_CANCEL_CONFIRM_READS):
            snap = await broker_order(account, order_id)
            if is_terminal(snap):
                break
            if attempt + 1 < chase._CH_CANCEL_CONFIRM_READS:
                await asyncio.sleep(chase._CH_CANCEL_CONFIRM_WAIT_S)
    if not is_terminal(snap):
        raise Unconfirmed(f"cancel of order {order_id} is not confirmed by the broker")
    return snap


async def fetch_row(row_id: int):
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        return (await s.execute(select(AlgoOrder).where(AlgoOrder.id == row_id))).scalar_one()


def _chase_stop_wait() -> float:
    """A chase may sleep one interval, then make a broker call, before it looks."""
    from backend.api.algo.chase import _CH_BROKER_CALL_TIMEOUT_S
    from backend.api.algo.chase_tiers import tier_numbers
    return max(CHASE_STOP_WAIT_S, tier_numbers("low")["interval_seconds"] + _CH_BROKER_CALL_TIMEOUT_S)


async def _wait_chase_ended(row_id: int) -> None:
    from backend.api.algo.chase import is_chase_active
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _chase_stop_wait()
    while is_chase_active(row_id):
        if loop.time() >= deadline:
            raise Unconfirmed("the running chase has not stopped yet; it was told to stop and "
                              "will cancel its own order when it wakes")
        await asyncio.sleep(_POLL_S)


def _newly_filled(row, before: "dict | None", before_id: str, now: dict, now_id: str) -> int:
    """Fills since `before`, also when the chase swapped the broker order."""
    def qty(snap, key):
        return contracts(row.exchange, row.symbol, row.account, (snap or {}).get(key) or 0)
    filled_now = qty(now, "filled_quantity")
    if before_id and now_id == before_id:
        return max(0, filled_now - qty(before, "filled_quantity"))
    open_before = (qty(before, "quantity") - qty(before, "filled_quantity") if before
                   else int(row.quantity or 0) - int(row.filled_quantity or 0))
    # The replacement was sized for what was still open: the shortfall had filled.
    return max(0, open_before - qty(now, "quantity")) + filled_now


async def stop_row(row_id: int, variety: str = "regular",
                   seen: "tuple[str, dict, int] | None" = None) -> Stopped:
    """Persist the kill intent, end the chase, cancel the current broker order
    and confirm it. Leaves the row marked chase-active so a postback cannot
    finalise it meanwhile: the caller must `release_chase_hold(row_id)`.
    `seen` is (order id, snapshot, row filled) the caller sized against: fills
    count from it, so one recorded on the row since is not counted twice."""
    from backend.api.algo import chase
    from backend.api.algo.chase_state import hold_chase_active
    from backend.api.algo.kill_intent import persist_kill_intent

    row = await fetch_row(row_id)
    if seen:
        before_id, before, row_filled = seen
    else:
        row_filled = int(row.filled_quantity or 0)
        before_id = str(row.broker_order_id or "")
        before = await broker_order(row.account, before_id) if before_id else None
    if before_id and before is None:   # nothing has been touched yet
        raise Unconfirmed(f"order {before_id} cannot be read at the broker")
    filled_before = max(row_filled, contracts(
        row.exchange, row.symbol, row.account, (before or {}).get("filled_quantity") or 0))
    had_chase = chase.is_chase_active(row_id)
    if not await persist_kill_intent(row_id):
        raise Unconfirmed("the kill intent could not be saved")
    chase.mark_order_killed(row_id)
    chase.mark_killed(before_id)
    await _wait_chase_ended(row_id)
    hold_chase_active(row_id)
    try:
        row = await fetch_row(row_id)
        order_id = str(row.broker_order_id or "")
        if not order_id:
            if had_chase and row.status == "CANCELLED":   # killed before it placed
                return Stopped(row, "", "CANCELLED", 0, filled_before)
            raise Unconfirmed("a working order has no broker order id")
        snap = await cancel_and_confirm(row.account, order_id, row.exchange, variety)
        newly = _newly_filled(row, before, before_id, snap, order_id)
    except BaseException:
        from backend.api.algo.chase_state import release_chase_hold
        release_chase_hold(row_id)
        raise
    return Stopped(row, order_id, str(snap["status"]).upper(), newly,
                   max(int(row.filled_quantity or 0), filled_before + newly))


async def end_row(row_id: int, order_id: str, filled: int, note: str) -> None:
    """Record a confirmed cancel on the row and book what had filled."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from backend.api.routes.orders_partial_fill import settle_ended_orders
    async with async_session() as s:
        row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == row_id)
                               .with_for_update())).scalar_one()
        if row.status in ("OPEN", "CANCEL_FAILED", "CANCELLED"):
            row.status = "CANCELLED"
            row.filled_quantity = max(int(row.filled_quantity or 0), filled)
        row.detail = f"{(row.detail or '')[:200]} · {note}"
        await s.commit()
    await settle_ended_orders([row_id], order_id)
