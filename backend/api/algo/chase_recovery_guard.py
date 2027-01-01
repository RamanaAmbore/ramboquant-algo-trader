"""What restart / HALT recovery may replace (#212).

Only an order the chase or recovery itself cancelled is replaced. Those ids are
in the row's superseded list; an order ended any other way (cancelled at the
broker, rejected, expired) settles the row, and an unclear state places nothing.
"""
from __future__ import annotations

import asyncio
import time
from datetime import timezone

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


def _could_be_live(order: dict) -> bool:
    """Still working, or ended with something filled. An order that ended with
    nothing filled left no position and cannot trade again."""
    from backend.api.algo.chase import _CH_CONFIRMED_GONE_STATUSES
    return (str(order.get("status") or "").upper() not in _CH_CONFIRMED_GONE_STATUSES
            or bool(int(order.get("filled_quantity") or 0)))


def _known_broker_id(account: str) -> "str | None":
    """Type of a loaded account, never a filled-in Kite default. `get_broker`
    (and a conn_service not yet redeployed) say Kite for an untyped account, so in
    conn-service mode the type counts only with the connection class that goes with it."""
    from backend.brokers.client import is_cutover_on
    if is_cutover_on():
        from backend.brokers.client.remote_broker import list_remote_accounts
        from backend.api.helpers.kite_accounts import is_kite_broker_id
        row = next((r for r in list_remote_accounts() if r.get("account") == account), {})
        bid = row.get("broker_id")
        if is_kite_broker_id(bid) and row.get("conn_cls") != "KiteConnection":
            return None
        return bid
    from backend.brokers.connections import Connections
    conns = Connections()
    return getattr(conns, "_broker_id_map", {}).get(account) if account in conns.conn else None


async def _proves_absence(row, own_id: str, book: dict) -> bool:
    """The book would have shown an unsaved order by its tag. With an own order:
    it shows the tag on it. Without one: a Kite book (Dhan and Groww carry no
    tag) for a row of today's session (the book holds today's orders only)."""
    if own_id:
        return str(book[own_id].get("tag") or "") == f"rq-{row.id}"
    from backend.api.helpers.kite_accounts import is_kite_broker_id
    from backend.api.routes.orders_partial_fill import _created_today
    if not _created_today(row):
        return False
    return is_kite_broker_id(await asyncio.to_thread(_known_broker_id, row.account))


def _is_this_leg(order: dict, row) -> bool:
    return (str(order.get("tradingsymbol") or "") == str(row.symbol)
            and str(order.get("transaction_type") or "").upper()
            == str(row.transaction_type).upper())


async def unsaved_order(row, own_id: "str | None") -> "str | None":
    """A restart between placing an order and saving its id leaves it unknown to
    the row. Fresh read of the account's book: the id of that order, "" when it
    is proven there is none, None (alerted) when neither can be shown."""
    from backend.api.algo import chase
    from backend.api.routes.orders_partial_fill import _superseded_ids
    own_id = str(own_id or "")
    try:
        broker = chase._get_broker(row.account)
        book = {str(o.get("order_id")): o for o in await chase._run(broker.orders) or []}
        if own_id and own_id not in book:
            raise LookupError("the row's own order is not in the book")
    except Exception as e:
        logger.warning("[CHASE-RECOVERY] order book unreadable for #%s: %s", row.id, e)
        alert_unreadable(row, own_id or "(never saved)")
        return None
    known = set(_superseded_ids(row)) | {own_id}
    others = [i for i, o in book.items() if i not in known
              and str(o.get("tag") or "") == f"rq-{row.id}" and _could_be_live(o)]
    if len(others) > 1 or not all(_is_this_leg(book[i], row) for i in others):
        alert_once(row, "unsaved-orders", (
            f"Chase recovery: unsaved order(s) {', '.join(others)} carry this row's tag but "
            f"cannot be taken over as its one order; nothing was placed. Check the broker's "
            f"order book."))
        return None
    if others:
        return others[0]
    if await _proves_absence(row, own_id, book):
        return ""
    alert_once(row, "no-proof", (
        f"Chase recovery: the broker's book cannot show whether an order was already placed "
        f"for this row, so nothing was placed. Check the broker's order book."))
    return None


async def save_order_id(session_factory, row, broker_order_id: str) -> str:
    from sqlalchemy import update
    from backend.api.models import AlgoOrder
    async with session_factory() as s:
        await s.execute(update(AlgoOrder).where(AlgoOrder.id == row.id)
                        .values(broker_order_id=broker_order_id))
        await s.commit()
    row.broker_order_id = broker_order_id
    logger.warning("[CHASE-RECOVERY] #%s: recovered unsaved order %s", row.id, broker_order_id)
    return broker_order_id


async def adopt_unsaved(session_factory, row, own_id: str) -> "str | None":
    """`unsaved_order`, saving a found id on the row."""
    found = await unsaved_order(row, own_id)
    return await save_order_id(session_factory, row, found) if found else found


def never_sent(row) -> bool:
    """Proven to have no order at the broker, and not one recovery may place: a
    row that never had an order (no id, no superseded ids, no fill), unless it is
    an agent or expiry close, which resumes behind the position check."""
    from backend.api.algo.expiry_close_resume import is_expiry_close_row
    from backend.api.routes.orders_partial_fill import _superseded_ids
    if _superseded_ids(row) or int(getattr(row, "filled_quantity", 0) or 0):
        return False
    # ticket and basket rows carry the manual agent's id, so the writer's own
    # `source` is what marks an agent close (a ticket's source is client-supplied)
    agent_row = (str(getattr(row, "source", None) or "").startswith("agent:")
                 and not str(getattr(row, "detail", None) or "").startswith("[LIVE-TICKET]"))
    own_close = (getattr(row, "intent", None) == "close"
                 and (agent_row or is_expiry_close_row(row)))
    return not own_close


async def settle_never_sent(session_factory, row) -> str:
    """REJECTED under the row lock, unless it gained an id or ended meanwhile."""
    from sqlalchemy import select
    from backend.api.models import AlgoOrder
    from backend.api.routes.orders_row_notify import notify_row_closed
    async with session_factory() as s:
        fresh = (await s.execute(
            select(AlgoOrder).where(AlgoOrder.id == row.id).with_for_update())).scalar_one_or_none()
        if fresh is None or fresh.status != "OPEN" or fresh.broker_order_id:
            return ENDED
        fresh.status = "REJECTED"
        fresh.detail = (fresh.detail or "")[:200] + " · never reached the broker"
        await s.commit()
        notify_row_closed(fresh)
    alert_once(row, "never-sent", (
        "Chase recovery: this order never reached the broker and was not placed; "
        "place it again if still wanted."))
    return ENDED


async def adopt_for_recovery(session_factory, row, db_fill: tuple):
    """Recovery of a row with no saved id: the order's id, else what recovery
    returns at once (`db_fill` when it may place, None: unproven, ENDED)."""
    found = await adopt_unsaved(session_factory, row, "")
    if found:
        return found
    if found is None:
        return None
    return await settle_never_sent(session_factory, row) if never_sent(row) else db_fill


def _late_orders(row, book: dict, own: str, replaced: set) -> list[dict]:
    """The book's orders of this row that may still matter. One the chase
    replaced matters only while it still works."""
    from backend.api.algo.chase import _CH_CONFIRMED_GONE_STATUSES
    return [o for i, o in book.items()
            if (i == own or str(o.get("tag") or "") == f"rq-{row.id}") and _could_be_live(o)
            and not (i in replaced
                     and str(o.get("status") or "").upper() in _CH_CONFIRMED_GONE_STATUSES)]


async def _unproven(row, own: str, book: dict, found: bool) -> list[str]:
    """What the book cannot show about a killed row, as alert notes."""
    if own and own not in book:
        return [f"its saved order {own} is not in the broker's book; check there"]
    if found or await _proves_absence(row, own, book):
        return []
    return ["the broker's book cannot show that no order of it is still resting; check there"]


async def stop_late_order(session_factory, row) -> None:
    """A killed row (operator kill, abandoned ticket) can still have an order at
    the broker: placed late, or its id never saved. Cancel it, else alert. One
    alert per row: what was found, and what the book cannot show."""
    from backend.api.algo import chase
    from backend.api.algo.kill_intent import has_kill_intent
    if not has_kill_intent(row) or chase.is_chase_active(row.id):
        return
    from backend.api.routes.orders_partial_fill import _superseded_ids
    own = str(getattr(row, "broker_order_id", None) or "")
    try:
        broker = chase._get_broker(row.account)
        book = {str(o.get("order_id")): o for o in await chase._run(broker.orders) or []}
        found = _late_orders(row, book, own, set(_superseded_ids(row)))
        notes = [await _cancel_late_order(session_factory, row, o, own) for o in found]
        notes += await _unproven(row, own, book, bool(found))
        if notes:
            alert_once(row, "late", (
                f"Chase recovery: this order was stopped, but {'; '.join(notes)}."))
    except Exception as e:
        logger.warning("[CHASE-RECOVERY] killed row #%s not checked: %s", row.id, e)
        alert_unreadable(row, own or "(never saved)")


async def _cancel_late_order(session_factory, row, order: dict, own: str) -> str:
    """Cancel it when it is this row's leg and still works; says what happened."""
    from backend.api.algo import chase
    order_id = str(order.get("order_id"))
    over = str(order.get("status") or "").upper() in chase._CH_CONFIRMED_GONE_STATUSES
    outcome = ("has a fill; check the position and the order book" if over
               else "was left alone: other symbol or side")
    if not over and (order_id == own or _is_this_leg(order, row)):
        if not own:
            own = await save_order_id(session_factory, row, order_id)  # the order poll settles it
        try:
            await chase._run(chase._cancel_order, row.account, order_id,
                             order.get("variety") or "regular", row.exchange)
            outcome = "was still resting; a cancel was sent"
        except Exception as e:
            logger.warning("[CHASE-RECOVERY] cancel of %s failed: %s", order_id, e)
            outcome = "is still resting and could not be cancelled"
    return f"broker order {order_id} {outcome}"


async def current_order(session_factory, row, own_id: str, query):
    """The order recovery should work on: (id, status), or what recovery returns
    at once (None: nothing may be placed, ENDED: the row is settled). `query`
    reads an order's status and cancels it while it rests."""
    status = await query(own_id)
    # an id recovery itself cancelled has no replacement yet: nothing to look up
    if not (status and status.get("over")) or str(own_id) in _CANCEL_SENT:
        return own_id, status
    # the own order is over, so a replacement may exist whose id was never saved
    other = await adopt_unsaved(session_factory, row, own_id)
    if other is None:
        return None
    if other:
        own_id, status = other, await query(other)
    if status and ended_outside(row, own_id, status.get("over", "")):
        return await settle_outside_end(row, own_id)
    return own_id, status


async def resume_unsaved(row_id: int) -> bool:
    """Before a released close is placed again: True when it must not be. An order
    already placed is handed to the 30s deferred sweep (HALT, kill, status and
    position checks are all there). Unproven absence is tried again next pass."""
    from sqlalchemy import select
    from backend.api.background_tasks import order_tasks as ot
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == row_id))).scalar_one_or_none()
    if row is None or row.status != "OPEN" or row.broker_order_id:
        return False
    found = await unsaved_order(row, "")
    if found == "":
        return _refuse_opening_resume(row)
    if found is None:
        ot._STUCK_OPEN_RETRIED.discard(row_id)
        return True
    async with async_session() as s:
        row = (await s.execute(
            select(AlgoOrder).where(AlgoOrder.id == row_id).with_for_update())).scalar_one()
        hand_to_recovery(row, found)
        await s.commit()
    return True


def _refuse_opening_resume(row) -> bool:
    """A released repeated-rejection hold "(resuming chase)" that is not a close:
    the stuck-OPEN retry only places closes, so it places nothing and alerts."""
    if "(resuming chase)" not in (row.detail or "") or row.intent == "close":
        return False
    from backend.api.background_tasks import order_tasks as ot
    ot._STUCK_OPEN_ALERTED.add(row.id)
    alert_once(row, "opening-resume", (
        "Chase recovery: this released order was not resumed and may be an opening order, "
        "so nothing was placed. Cancel it first, then place it again if still wanted."))
    return True


def hand_to_recovery(row, broker_order_id: str) -> None:
    """Record an order found by tag on its row (caller holds the row and
    commits). A chased row, or a released hold, is also left to the 30s deferred
    sweep, which works the order; a released close hold is always a close."""
    from backend.api.background_tasks import order_tasks as ot
    row.broker_order_id = broker_order_id
    released = "released by" in (getattr(row, "detail", None) or "")
    if row.status != "OPEN" or not (released or getattr(row, "next_attempt_at", None)):
        return
    # a released repeated-rejection hold "(resuming chase)" may be an opening order
    if released and "(resuming chase)" not in row.detail:
        row.intent = "close"
    row.next_attempt_at = time.time()  # a restart recovers it too
    ot._HALT_DEFERRED_LIVE_CHASE_ROWS.add(row.id)
    logger.warning("[CHASE-RECOVERY] #%s: took over unsaved order %s", row.id, broker_order_id)


def left_to_a_sweep(row, cutoff, deferred: set) -> bool:
    """Boot recovery leaves this row to a 30s sweep. A released close with no id
    belongs to the stuck-OPEN retry alone. A row created just before the restart
    joins `deferred`, which rechecks it (running, killed, HALT, position) first."""
    if getattr(row, "broker_order_id", None) == "" and "released by" in (getattr(row, "detail", None) or ""):
        return True
    created = getattr(row, "created_at", None)
    if created is None:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    if created < cutoff:
        return False
    deferred.add(row.id)
    return True


async def overtaken(session_factory, row_id: int) -> bool:
    """Fresh read just before the relaunch: ended or cancelled meanwhile."""
    from sqlalchemy import select
    from backend.api.algo.kill_intent import operator_stopped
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
