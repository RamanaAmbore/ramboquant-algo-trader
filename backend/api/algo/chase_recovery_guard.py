"""What restart / HALT recovery may replace (#212).

Only an order the chase or recovery itself cancelled is replaced. Those ids are
in the row's superseded list; an order ended any other way (cancelled at the
broker, rejected, expired) settles the row, and an unclear state places nothing.
"""
from __future__ import annotations

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# (row id, reason) already alerted: the 30s sweep revisits the same rows.
_ALERTED: set[tuple] = set()

ENDED = "ended"

# Orders recovery asked the broker to cancel but has not yet seen gone. Kept out
# of the superseded list (which means replaced) until then.
_CANCEL_SENT: set[str] = set()


def cancel_sent(broker_order_id: str) -> None:
    _CANCEL_SENT.add(str(broker_order_id))


def alert_once(row, reason: str, error: str) -> None:
    key = (row.id, reason)
    if key in _ALERTED:
        return
    _ALERTED.add(key)
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        send_order_failure_alert(
            account=row.account, symbol=row.symbol,
            exchange=getattr(row, "exchange", ""),
            side=getattr(row, "transaction_type", ""),
            qty=getattr(row, "quantity", 0), mode="live", source="chase-recovery",
            agent_id=getattr(row, "agent_id", None), error=error, bypass_gates=True,
        )
    except Exception as e:
        logger.warning("[CHASE-RECOVERY] alert failed for #%s: %s", row.id, e)


def ended_outside(row, broker_order_id: str, state: str) -> bool:
    """The order was already over, not filled, and nobody here cancelled it."""
    from backend.api.algo.chase import _CH_CONFIRMED_GONE_STATUSES
    from backend.api.routes.orders_partial_fill import _superseded_ids
    return (state in _CH_CONFIRMED_GONE_STATUSES and state != "COMPLETE"
            and str(broker_order_id) not in _CANCEL_SENT
            and str(broker_order_id) not in _superseded_ids(row))


def unusable(status: "dict | None", quantity: int, row, broker_order_id: str) -> bool:
    """No readable order state, so nothing may be placed. None: the cancel step
    already alerted."""
    if status and status.get("status") and quantity > 0:
        return False
    if status is not None:
        alert_unreadable(row, broker_order_id)
    return True


def alert_unreadable(row, broker_order_id: str) -> None:
    alert_once(row, "unreadable", (
        f"Chase recovery: order {broker_order_id} cannot be read, so nothing was placed; "
        f"check the broker's order book."))


async def overtaken(session_factory, row_id: int) -> bool:
    """Fresh read just before the relaunch: ended or cancelled meanwhile."""
    from sqlalchemy import select
    from backend.api.algo.actions_live_chase_stop import operator_stopped
    from backend.api.models import AlgoOrder
    async with session_factory() as s:
        row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == row_id))).scalar_one_or_none()
    return row is None or row.status != "OPEN" or operator_stopped(row)


async def settle_outside_end(row, broker_order_id: str) -> "str | None":
    """Finalise the row from broker truth (books any part fill). None when the
    truth cannot be read: retried later, and nothing is placed."""
    from backend.api.routes.orders_helpers import apply_order_truth, get_broker_order_truth
    try:
        truth = await get_broker_order_truth(broker_order_id)
        ended = truth.available and truth.algo_status is not None
        if ended:
            await apply_order_truth(row.id, truth)
    except Exception as e:
        logger.warning("[CHASE-RECOVERY] settle failed for #%s: %s", row.id, e)
        ended = False
    alert_once(row, "outside-end", (
        f"Chase recovery: order {broker_order_id} was ended outside the chase, so it was "
        f"not replaced; check the broker's order book and the position."))
    return ENDED if ended else None
