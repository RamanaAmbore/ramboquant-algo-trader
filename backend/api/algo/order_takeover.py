"""A loss stop or expiry close clears a profit-booking order on the same
contract (#224). The one place that knows which orders may be cleared by whom.

The class comes from `agents.order_class`, never from a slug. Only a close may
clear, only a take-profit row or a profit-booking close on the same side, and
only when every holder qualifies. Cancel, confirm, re-read, then the caller
places what remains. Anything unconfirmed or unreadable places nothing.
"""
from datetime import datetime, timezone

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

LOSS_STOP, EXPIRY_CLOSE, PROFIT_BOOKING = "loss_stop", "expiry_close", "profit_booking"
PRIORITY_CLASSES = (LOSS_STOP, EXPIRY_CLOSE)
CLOSE_ACTIONS = ("close_position", "chase_close_positions", "expiry_close")
TAKEN_MARKER = "[TAKEN-OVER]"


async def order_class(agent_id) -> "str | None":
    """The agent's protective class; None when unset or unreadable."""
    if not isinstance(agent_id, int):
        return None
    try:
        from sqlalchemy import select
        from backend.api.database import async_session
        from backend.api.models import Agent
        async with async_session() as s:
            value = (await s.execute(
                select(Agent.order_class).where(Agent.id == agent_id))).scalar_one_or_none()
        return value if isinstance(value, str) else None
    except Exception as e:
        logger.warning(f"order class of agent {agent_id} unreadable: {e}")
        return None


async def _is_profit_booking(row) -> bool:
    if row.parent_order_id is not None:   # a take-profit child
        return True
    return await order_class(row.agent_id) == PROFIT_BOOKING


async def cleared_this_session(account: str, exchange: str, symbol: str,
                               product: "str | None") -> bool:
    """A profit-booking order on this contract was cleared today: the profit
    agent must not stage it again."""
    from sqlalchemy import func, select
    from backend.api.algo.expiry_freeze import session_date_of
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    filters = [AlgoOrder.account == account, AlgoOrder.symbol == symbol,
               func.upper(AlgoOrder.exchange) == exchange.upper(),
               AlgoOrder.detail.contains(TAKEN_MARKER)]
    if product:
        filters.append(func.upper(AlgoOrder.product) == product.upper())
    try:
        async with async_session() as s:
            created = (await s.execute(select(AlgoOrder.created_at).where(*filters))).scalars().all()
    except Exception as e:
        logger.warning(f"cleared-order lookup failed for {symbol}: {e}")
        return True
    today = session_date_of(datetime.now(timezone.utc))
    return any(session_date_of(c) == today for c in created)


def _cannot_place(exchange: str, symbol: str) -> "str | None":
    """The conditions `chase_order` refuses on: do not cancel for nothing."""
    from backend.shared.helpers.utils import is_prod_branch
    if not is_prod_branch():
        return "live orders are placed on the production branch only"
    from backend.api.algo.agent_engine import _build_now_ctx, _symbol_exchange_open
    try:
        open_now = _symbol_exchange_open(exchange, _build_now_ctx(), symbol)
    except Exception as e:
        return f"market hours could not be checked: {e}"
    return None if open_now else f"{exchange} is closed"


async def _closable(row, side: str) -> "int | None":
    """Contracts of the position a `side` order can still close."""
    from backend.api.routes.orders_leg_checks import _read_net
    net = await _read_net(row)
    return None if net is None else int(max(0, -net if side == "BUY" else net))


async def _mark(row_id: int, slug: str) -> None:
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == row_id)
                               .with_for_update())).scalar_one()
        row.detail = f"{(row.detail or '')[:200]} · {TAKEN_MARKER} by {slug}"
        await s.commit()


async def _clear_one(row, slug: str) -> int:
    """Cancel one holder. Returns contracts that filled meanwhile."""
    from backend.api.algo import order_stop
    from backend.api.algo.chase_state import release_chase_hold
    if row.status == "HELD":   # row lock, so an auto release cannot also send it
        from backend.api.algo.order_release import cancel_held_order
        if (await cancel_held_order(row.id, f"agent:{slug}"))["ok"]:
            await _mark(row.id, slug)
            return 0
        row = await order_stop.fetch_row(row.id)
        if row.status != "OPEN":
            raise order_stop.Unconfirmed(f"held order #{row.id} is now {row.status}")
    from backend.api.routes.orders_place import _TP_HALT_DEFER_MARKER, _opp_cancel_stale_tp_row
    if not row.broker_order_id and _TP_HALT_DEFER_MARKER in (row.detail or ""):
        await _opp_cancel_stale_tp_row(row.id, f"cleared by {slug}")
        if (await order_stop.fetch_row(row.id)).status != "CANCELLED":
            raise order_stop.Unconfirmed(f"take-profit #{row.id} could not be cancelled")
        await _mark(row.id, slug)
        return 0
    stopped = await order_stop.stop_row(row.id)
    try:
        if stopped.status == "COMPLETE":
            raise order_stop.Unconfirmed(f"order #{row.id} filled while it was being cancelled")
        await order_stop.end_row(row.id, stopped.order_id, stopped.filled,
                                 f"{TAKEN_MARKER} by {slug}")
    finally:
        release_chase_hold(row.id)
    return stopped.newly


def _audit(slug: str, agent_id, row, account: str) -> None:
    try:
        from backend.api.audit import write_audit_event
        from backend.shared.helpers.utils import mask_account
        write_audit_event(
            category="agent.action", action="AGENT_ORDER_TAKEOVER",
            actor_username=f"agent:{slug}", actor_role="system",
            target_type="order", target_id=str(row.id),
            summary=(f"cleared profit-booking order #{row.id} ({row.status}) "
                     f"{row.symbol} acct={mask_account(account)}"),
            status_code=200,
        )
    except Exception as e:
        logger.warning(f"takeover audit failed: {e}")


def _name(row) -> str:
    return f"profit-booking order #{row.id} ({row.broker_order_id or 'held, never sent'})"


def _so_far(gone: list, attempting=None) -> str:
    """What a failed takeover has already cancelled, for the alert."""
    parts = [f"already cancelled: {', '.join(map(_name, gone))}"] if gone else []
    if attempting is not None:
        parts.append(f"{_name(attempting)} may also have been cancelled")
    return f" ({'; '.join(parts)})" if parts else ""


async def clear_profit_booking(agent, action: str, account: str, exchange: str, symbol: str,
                               product: "str | None", side: str, qty: int, read_at=None,
                               proceed=None) -> "tuple[int, str, set] | None":
    """None: not a takeover case. Else (quantity to place, why nothing when 0,
    ids of the rows cleared). The caller holds the position lock."""
    agent_id, slug = getattr(agent, "id", None), getattr(agent, "slug", None) or "unknown"
    if action not in CLOSE_ACTIONS or await order_class(agent_id) not in PRIORITY_CLASSES:
        return None
    from backend.api.algo.order_inflight import holding_rows
    gone, attempting, cleared = [], None, set()
    try:
        holders = await holding_rows(account, exchange, symbol, product, read_at=read_at)
        for row in holders:
            if not (row.status in ("HELD", "OPEN") and row.transaction_type == side
                    and await _is_profit_booking(row)):
                return None
        if not holders:
            return None
        if why := _cannot_place(exchange, symbol):
            return 0, why, set()
        if proceed is not None and not await proceed():
            return 0, "this close would not be placed, so nothing was cancelled", set()
        before = await _closable(holders[0], side)
        if not before:
            return 0, "the position is flat or could not be read", set()
        filled = 0
        for row in holders:
            attempting = row
            filled += await _clear_one(row, slug)
            attempting = None
            gone.append(row)
            cleared.add(row.id)
            _audit(slug, agent_id, row, account)
        after = await _closable(holders[0], side)
    except Exception as e:
        logger.error(f"[TAKEOVER] {slug}: {symbol}: {e}")
        return 0, (f"takeover of the profit-booking order failed: {e}"
                   f"{_so_far(gone, attempting)}"), set()
    if after is None:
        return 0, f"the position could not be re-read{_so_far(gone)}", cleared
    remaining = min(qty - max(filled, before - after), after)
    if remaining <= 0:
        return 0, f"nothing left to close{_so_far(gone)}", cleared
    return remaining, "", cleared
