"""
Close out a live AlgoOrder row the broker refused, and tell open screens (#168).

This module never imports from orders, orders_place or orders_basket.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.tasks import spawn_retained

logger = get_logger("backend.api.routes.orders")


def notify_row_closed(row) -> None:
    """Broadcast `order_update` + `book_changed` for a row that ended without a
    fill (fills already have their own postback fan-out). Never raises."""
    status = str(getattr(row, "status", "") or "")
    if status in ("OPEN", "FILLED", ""):
        return
    try:
        from backend.api.cache import invalidate
        from backend.api.routes.ws import broadcast
        invalidate("orders")
        symbol = getattr(row, "symbol", "")
        broadcast(json.dumps({
            "event": "order_update", "status": status,
            "order_id": getattr(row, "broker_order_id", "") or "",
            "tradingsymbol": symbol,
            "transaction_type": getattr(row, "transaction_type", ""),
            "quantity": getattr(row, "quantity", 0),
        }))
        broadcast(json.dumps({
            "event": "book_changed", "exchange": getattr(row, "exchange", ""),
            "tradingsymbol": symbol, "reason": status,
            "ts": int(time.time() * 1000),
        }))
        if status == "REJECTED" and not getattr(row, "broker_order_id", None):
            spawn_retained(_adopt_broker_id(SimpleNamespace(
                id=row.id, symbol=symbol, transaction_type=row.transaction_type,
                account=getattr(row, "account", ""),
                basket_tag=getattr(row, "basket_tag", None),
                created_at=getattr(row, "created_at", None))))
    except Exception as e:
        logger.warning(f"order row notify failed: {e}")


async def _adopt_broker_id(snap) -> None:
    """The broker book may hold the refused order under the row's tag. Without
    its id on the row, the order grids show the two as separate pills."""
    try:
        from sqlalchemy import select
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        from backend.api.routes.orders_no_id_guard import find_order_id_by_tag
        _, found = await find_order_id_by_tag(snap)
        if not found:
            return
        async with async_session() as s:
            row = (await s.execute(
                select(AlgoOrder).where(AlgoOrder.id == snap.id).with_for_update()
            )).scalar_one_or_none()
            if row is None or row.status != "REJECTED" or (row.broker_order_id or ""):
                return
            row.broker_order_id = found
            await s.commit()
    except Exception as e:
        logger.debug(f"refused order row #{snap.id}: broker id not adopted: {e}")


def _is_definitive_refusal(exc: Exception) -> bool:
    """True only when the broker said no. A timeout, network or unclassified
    error may still have placed the order, and REJECTED is final."""
    from backend.api.algo.chase import _ch_is_recoverable_error
    from backend.brokers.errors import BrokerNetworkError, BrokerRateLimitError
    if isinstance(exc, (TimeoutError, ConnectionError, BrokerNetworkError,
                        BrokerRateLimitError)):
        return False
    # SDK and wrapped errors are often untyped (requests ReadTimeout, a chase
    # RuntimeError): a transport-shaped one is never a refusal (#169).
    text = f"{type(exc).__name__} {exc}".lower()
    if any(h in text for h in ("timeout", "timed out", "unreachable", "connection")):
        return False
    return not _ch_is_recoverable_error(exc)


async def reject_refused_row(algo_order_id: "int | None", exc: Exception) -> None:
    """Mark the pre-persisted row REJECTED after a definitive refusal. Only an
    OPEN row with no broker id is touched. Best-effort."""
    if algo_order_id is None or not _is_definitive_refusal(exc):
        return
    try:
        from sqlalchemy import select
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        from backend.shared.helpers.utils import mask_account_in_text
        async with async_session() as s:
            row = (await s.execute(
                select(AlgoOrder).where(AlgoOrder.id == algo_order_id).with_for_update()
            )).scalar_one_or_none()
            if row is None or row.status != "OPEN" or (row.broker_order_id or ""):
                return
            reason = mask_account_in_text(str(exc)) or str(exc)
            row.status = "REJECTED"
            row.detail = (row.detail or "")[:200] + f" · {reason[:120]}"
            await s.commit()
        notify_row_closed(row)
    except Exception as e:
        logger.warning(f"refused order row #{algo_order_id} not finalised: {e}")
