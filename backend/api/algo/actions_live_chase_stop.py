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
                AlgoOrder.broker_order_id,
            ).where(*where))).all())
    except Exception as e:
        logger.warning(f"[LIVE] chase lookup for cancel failed: {e}")
        return []


def _deferred(row_id) -> bool:
    """Waiting for the 30s recovery sweep: no running chase, but one is still due."""
    from backend.api.background_tasks.order_tasks import _HALT_DEFERRED_LIVE_CHASE_ROWS
    return row_id in _HALT_DEFERRED_LIVE_CHASE_ROWS


async def stop_chase_for_order(order_id: str) -> "list[int]":
    """Row ids whose kill must survive a restart: a running chase, or an id
    the chase has already replaced."""
    from backend.api.algo.chase import is_chase_active, mark_order_killed
    from backend.api.models import AlgoOrder
    stopped = []
    # The chase may have replaced this id already; the row remembers old ids.
    for row in await _rows(
        (AlgoOrder.broker_order_id == order_id)
        | AlgoOrder.superseded_broker_order_ids_json.contains(f'"{order_id}"')
    ):
        if is_chase_active(row.id) or _deferred(row.id) or getattr(row, "broker_order_id", order_id) != order_id:
            stopped.append(row.id)
        mark_order_killed(row.id)
    return stopped


async def persist_stopped(row_ids: "list[int]", cancelled_order_id: "str | None" = None,
                          done: "tuple | None" = None, sent: tuple = ()) -> None:
    """Same restart-proof marker the manual cancel writes (#192). With the id of
    an order the broker just cancelled, its part fill is booked too (#211)."""
    from backend.api.algo.kill_intent import persist_kill_intent
    for row_id in row_ids:
        await persist_kill_intent(row_id)
    if done is not None:  # cancel-all settles once, after every account (#212)
        done[0].extend(row_ids)
        done[1].extend(sent)
    if cancelled_order_id:
        from backend.api.routes.orders_partial_fill import settle_ended_orders
        await settle_ended_orders(row_ids, cancelled_order_id)


async def resolve_replaced_cancel(order_id: str, account: str) -> "tuple[str | None, str, int | None]":
    """A manual cancel of an id no row holds now: (id to cancel, exchange, row id).

    The chase is stopped before any broker call, so it cannot place again even if
    the cancel fails. A None id means the chase has nothing resting to cancel."""
    from litestar.exceptions import HTTPException
    from sqlalchemy import select
    from backend.api.algo.chase import is_chase_active, mark_order_killed
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder, ALGO_ORDER_FINAL_STATUSES
    try:
        async with async_session() as s:
            row = (await s.execute(select(AlgoOrder).where(
                AlgoOrder.superseded_broker_order_ids_json.contains(f'"{order_id}"')
            ))).scalars().first()
    except Exception as e:
        logger.warning(f"[CANCEL] replaced-order lookup failed for {order_id}: {e}")
        row = None
    if row is None or row.account != account:
        return order_id, "", None
    # A row can read final while its chase is still going to place again.
    if row.status in ALGO_ORDER_FINAL_STATUSES and not is_chase_active(row.id):
        raise HTTPException(status_code=409, detail=(
            f"Order {order_id} was replaced and its order row is already {row.status}. "
            "Nothing was cancelled."))
    mark_order_killed(row.id)
    target = row.broker_order_id or (None if is_chase_active(row.id) else order_id)
    return target, row.exchange or "", row.id


def stop_running_chase(algo_id) -> bool:
    """Kill a row's chase before its order is cancelled, so a swap in flight
    cannot place again when that cancel fails. No chase running or deferred:
    nothing to do."""
    from backend.api.algo.chase import is_chase_active, mark_order_killed
    if isinstance(algo_id, int) and (is_chase_active(algo_id) or _deferred(algo_id)):
        mark_order_killed(algo_id)
        return True
    return False


async def stop_account_chases(account: str, symbol: "str | None" = None,
                              side: "str | None" = None,
                              agent_id: "int | None" = None) -> "list[int]":
    """Every running chase in scope, including one between two broker orders.
    Returns the row ids stopped."""
    from backend.api.algo.chase import is_chase_active, mark_order_killed
    from backend.api.models import AlgoOrder
    stopped = []
    mine = [] if agent_id is None else [AlgoOrder.agent_id == agent_id]
    for row in await _rows(AlgoOrder.account == account, AlgoOrder.mode == "live",
                           AlgoOrder.status.in_(("OPEN", "CANCEL_FAILED")), *mine):
        if symbol and str(row.symbol or "").upper() != symbol.upper():
            continue
        if side and str(row.transaction_type or "").upper() != side.upper():
            continue
        if is_chase_active(row.id) or _deferred(row.id):
            mark_order_killed(row.id)
            stopped.append(row.id)
    return stopped


async def own_order_ids(agent, account: str) -> "set[str]":
    """Broker order ids of the agent's working orders on the account (#224)."""
    from backend.api.models import AlgoOrder
    if getattr(agent, "id", None) is None:
        return set()
    rows = await _rows(AlgoOrder.account == account, AlgoOrder.agent_id == agent.id,
                       AlgoOrder.mode == "live",
                       AlgoOrder.status.in_(("OPEN", "CANCEL_FAILED")))
    return {str(r.broker_order_id) for r in rows if r.broker_order_id}
