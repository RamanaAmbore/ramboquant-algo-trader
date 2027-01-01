"""Post-close tail sweep for past-session live orders (#56 G8).

The periodic order poll stops while every segment is closed and its bulk order
book is day-scoped, so an order still OPEN at the last close whose postback was
lost stayed OPEN for ever. While closed, this reads each such row with the
targeted single-order status call and settles it through the normal reconcile.
A row whose broker state cannot be read, or is still live, is alerted once.
"""
import time
from datetime import datetime, timezone

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.exchanges import exch_or_default

logger = get_logger("backend.api.algo.order_poll")

_RECHECK_S = 3600
_LAST_CHECK: dict = {}
_ALERTED: set = set()


async def _past_session_rows(limit: int) -> list:
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from backend.shared.helpers.session_anchor import session_anchor
    cutoff = session_anchor(datetime.now(timezone.utc))
    async with async_session() as s:
        rows = (await s.execute(
            select(AlgoOrder).where(
                AlgoOrder.mode == "live",
                AlgoOrder.status.in_(["OPEN", "CANCEL_FAILED"]),
                AlgoOrder.created_at < cutoff,
                AlgoOrder.broker_order_id.is_not(None),
                AlgoOrder.broker_order_id != "",
            ).order_by(AlgoOrder.id).limit(limit)
        )).scalars().all()
    return list(rows)


def _alert_once(row, why: str) -> None:
    if row.id in _ALERTED:
        return
    _ALERTED.add(row.id)
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        send_order_failure_alert(
            account=row.account, symbol=row.symbol, exchange=row.exchange or "",
            side=row.transaction_type or "", qty=int(row.quantity or 0), mode="live",
            source="order-tail-sweep", error=f"Past-session order #{row.id}: {why}",
            bypass_gates=True,
        )
    except Exception as e:
        logger.warning(f"[ORDER-TAIL] alert failed for #{row.id}: {e}")


def _order_contracts(r, raw_qty: int) -> int:
    """The broker order's size in contracts; 0 when it cannot be converted (cold
    MCX lot size), so no fill total is derived from a figure in lots (#211)."""
    from backend.api.algo.chase import (
        ChaseConfig, _ch_mcx_lots_broker, _ch_reverse_translate_mcx_filled,
    )
    from backend.api.routes.orders_helpers import _mcx_qty_unverified
    exchange = exch_or_default(r.exchange)
    broker_id = "kite" if _ch_mcx_lots_broker(r.account) else ""
    if _mcx_qty_unverified(exchange, r.symbol, broker_id, raw_qty):
        return 0
    return _ch_reverse_translate_mcx_filled(
        ChaseConfig(exchange=exchange), r.symbol, r.account, raw_qty)


async def tail_sweep_once(limit: int = 50) -> int:
    """Returns the number of rows corrected. Never raises."""
    from backend.api.algo.chase import ChaseConfig, _ch_reverse_translate_mcx_filled, _order_status, _run
    from backend.api.algo.order_poll import reconcile_row_and_followup
    try:
        rows = await _past_session_rows(limit)
    except Exception as e:
        logger.warning(f"[ORDER-TAIL] query failed: {e}")
        return 0
    fixed = 0
    for r in rows:
        if time.monotonic() - _LAST_CHECK.get(r.id, -_RECHECK_S) < _RECHECK_S:
            continue
        _LAST_CHECK[r.id] = time.monotonic()
        try:
            st = await _run(_order_status, r.account, str(r.broker_order_id)) or {}
        except Exception as e:
            _alert_once(r, f"broker status could not be read ({type(e).__name__}); still {r.status}")
            continue
        status = str(st.get("status", "") or "").upper()
        if not status:
            _alert_once(r, f"broker returned no status; still {r.status}")
            continue
        snap = {str(r.broker_order_id): {
            "status": status,
            "average_price": float(st.get("average_price", 0) or 0),
            "filled_quantity": _ch_reverse_translate_mcx_filled(
                ChaseConfig(exchange=exch_or_default(r.exchange)), r.symbol, r.account,
                int(st.get("filled_quantity", 0) or 0)),
            "quantity": _order_contracts(r, int(st.get("quantity", 0) or 0)),
        }}
        if await reconcile_row_and_followup(r, snap, source="tail-sweep") is not None:
            fixed += 1
        else:
            _alert_once(r, f"broker still reports {status}; row stays {r.status}")
    return fixed
