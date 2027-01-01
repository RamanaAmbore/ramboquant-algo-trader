"""Session-end sweep for live orders still open (#56 G8, #224).

The periodic order poll stops while every segment is closed and its bulk order
book is day-scoped, so an order still OPEN at the close whose postback was lost
stayed OPEN for ever. While closed, this reads each such row with the targeted
single-order status call and settles it through the normal reconcile, only on a
broker-confirmed state. A past-session row that cannot be settled is alerted once.
"""
import time
from datetime import datetime, timedelta, timezone

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.exchanges import exch_or_default

logger = get_logger("backend.api.algo.order_poll")

_RECHECK_S = 3600
_MAX_REPLACED_READS = 5
_MIN_AGE = timedelta(minutes=5)   # a placement may still be in flight
_LAST_CHECK: dict = {}
_ALERTED: set = set()


async def _stale_rows(limit: int) -> list:
    """Live OPEN / CANCEL_FAILED rows, this session's included: every exchange is
    closed when this runs, and the broker's day book is still there. Rows checked
    recently are left out before the cap, so they cannot starve newer ones."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    now = time.monotonic()
    recent = [i for i, at in _LAST_CHECK.items() if now - at < _RECHECK_S]
    async with async_session() as s:
        rows = (await s.execute(
            select(AlgoOrder).where(
                AlgoOrder.mode == "live",
                AlgoOrder.status.in_(["OPEN", "CANCEL_FAILED"]),
                AlgoOrder.created_at < datetime.now(timezone.utc) - _MIN_AGE,
                AlgoOrder.id.not_in(recent),
            ).order_by(AlgoOrder.id).limit(limit)
        )).scalars().all()
    return list(rows)


def _past_session(row) -> bool:
    from backend.shared.helpers.session_anchor import session_anchor
    created = row.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return created < session_anchor(datetime.now(timezone.utc))


def _unsettleable(r) -> "str | None":
    """Why no broker answer can settle this row, else None."""
    from backend.api.routes.orders_partial_fill import _superseded_ids
    own = str(r.broker_order_id or "")
    if not own:
        return "no broker order id, so its state cannot be confirmed"
    if own in _superseded_ids(r):
        return "its order was replaced and the new one is not recorded"
    return None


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


def _unverified_fill(r, raw_filled: int) -> bool:
    """True when the broker's fill count cannot be turned into contracts (cold
    MCX lot size), so it must not be read as a quantity (#211)."""
    from backend.api.algo.chase import _ch_mcx_lots_broker
    from backend.api.routes.orders_helpers import _mcx_qty_unverified
    from backend.api.routes.orders_partial_fill import fill_in_lots
    broker_id = "kite" if _ch_mcx_lots_broker(r.account) else ""
    unloaded = _mcx_qty_unverified(exch_or_default(r.exchange), r.symbol, broker_id, raw_filled)
    return fill_in_lots(r.symbol, unloaded, raw_filled)


def _snap_entry(r, st: dict) -> dict:
    from backend.api.algo.chase import ChaseConfig, _ch_reverse_translate_mcx_filled
    raw = int(st.get("filled_quantity", 0) or 0)
    return {
        "status": str(st.get("status", "") or "").upper(),
        "average_price": float(st.get("average_price", 0) or 0),
        "filled_quantity": _ch_reverse_translate_mcx_filled(
            ChaseConfig(exchange=exch_or_default(r.exchange)), r.symbol, r.account, raw),
        "unverified_fill": _unverified_fill(r, raw),
    }


async def _replaced_entries(r) -> dict:
    """The newest orders a chase replaced on this row, so their fills are counted.
    These rows are from past sessions, whose history is often gone, so reading
    stops at the first failure. Unread ones are then reported as missing."""
    from backend.api.algo.chase import _order_status, _run
    from backend.api.routes.orders_partial_fill import _superseded_ids
    out = {}
    for old_id in _superseded_ids(r)[::-1][:_MAX_REPLACED_READS]:
        try:
            st = await _run(_order_status, r.account, old_id) or {}
            if not st.get("status"):
                break
            out[old_id] = _snap_entry(r, st)
        except Exception as e:
            logger.warning(f"[ORDER-TAIL] replaced order of #{r.id} not read: {e}")
            break
    return out


async def _settle(r) -> int:
    """Settle one row from broker truth, never on an unknown answer. Only a
    past-session row is alerted: today's may be a resting after-market order."""
    from backend.api.algo.chase import _order_status, _run
    from backend.api.algo.order_poll import reconcile_row_and_followup
    from backend.api.routes.orders_no_id_guard import no_id_row_must_wait

    def unsettled(why: str) -> int:
        if _past_session(r):
            _alert_once(r, f"{why}; still {r.status}")
        return 0

    if why := _unsettleable(r):   # a HALT-deferred take-profit has no id by design
        return 0 if no_id_row_must_wait(r) else unsettled(why)
    try:
        st = await _run(_order_status, r.account, str(r.broker_order_id)) or {}
    except Exception as e:
        return unsettled(f"broker status could not be read ({type(e).__name__})")
    status = str(st.get("status", "") or "").upper()
    if not status:
        return unsettled("broker returned no status")
    snap = await _replaced_entries(r)
    snap[str(r.broker_order_id)] = _snap_entry(r, st)
    if await reconcile_row_and_followup(r, snap, source="tail-sweep") is not None:
        return 1
    if "AMO" in status.split():   # queued for the next session: legitimately open
        return 0
    return unsettled(f"broker still reports {status}")


async def tail_sweep_once(limit: int = 50) -> int:
    """Returns the number of rows corrected. Never raises."""
    from backend.api.algo.chase import is_chase_active
    try:
        rows = await _stale_rows(limit)
    except Exception as e:
        logger.warning(f"[ORDER-TAIL] query failed: {e}")
        return 0
    fixed = 0
    for r in rows:
        if is_chase_active(r.id):
            continue
        _LAST_CHECK[r.id] = time.monotonic()
        fixed += await _settle(r)
    return fixed
