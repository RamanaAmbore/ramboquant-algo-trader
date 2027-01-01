"""Modify as cancel plus new order (#227), for the agent action and the route.

Everything that can be checked is checked before the cancel, so a refusal
leaves the original resting. The new order is placed only after the broker
confirms the old one is gone, for what is still unfilled, on the same
`AlgoOrder` row and tag. Anything unknown places nothing.
"""
import asyncio
import json
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace

from backend.api.algo import order_stop
from backend.api.algo.kill_intent import KILL_INTENT_MARKER
from backend.api.algo.order_inflight import position_lock
from backend.api.routes.orders_no_id_guard import REPLACEMENT_UNCONFIRMED
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_MARGIN_CODES = {"INSUFFICIENT_FUNDS", "MARGIN_SHORTFALL"}
_LIVE_STATUSES = ("OPEN", "CANCEL_FAILED")
_VARIETIES = ("regular", "amo")   # co, iceberg and auction carry fields we cannot rebuild
# In front of `detail` from before the cancel until the modify has ended.
PENDING_MARKER = "[MODIFY-PENDING]"
_WRITE_TRIES, _WRITE_WAIT_S = 3, 0.5
_NEEDED = ("tradingsymbol", "exchange", "transaction_type", "quantity", "order_type", "product")
# Dhan and Groww report stop orders in their own words.
_ORDER_TYPES = {"STOP_LOSS": "SL", "STOP_LOSS_MARKET": "SL-M", "SL_M": "SL-M"}


class Refused(ValueError):
    """The modify did not happen; the message says what is left working."""


def replacement_unwritten(row) -> bool:
    """The row still names the order a modify cancelled, so what is working is
    unknown: no broker answer about that id may end the row (#228)."""
    current = str(getattr(row, "broker_order_id", None) or "")
    return (bool(current) and PENDING_MARKER in str(getattr(row, "detail", None) or "")
            and f'"{current}"' in str(getattr(row, "superseded_broker_order_ids_json", None) or ""))


def truth_is_stale(row, truth) -> bool:
    """The row moved to another order id since the broker was read, or a
    modify's new order was never written on it: this answer must not end it."""
    current = getattr(row, "broker_order_id", truth.order_id)
    if truth.order_id and str(current or "") != truth.order_id:
        return True
    return truth.algo_status != "FILLED" and replacement_unwritten(row)


async def find_row(order_id: str):
    """The live row that holds this broker order id, now or before a chase
    replaced it."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    live = select(AlgoOrder).where(AlgoOrder.mode == "live")
    async with async_session() as s:
        row = (await s.execute(live.where(
            AlgoOrder.broker_order_id == str(order_id)))).scalars().first()
        return row or (await s.execute(live.where(
            AlgoOrder.superseded_broker_order_ids_json.contains(f'"{order_id}"')
        ))).scalars().first()


async def require_owner(agent, order_id: str):
    """An agent may modify or cancel only its own order (#224); the row."""
    row = await find_row(order_id)
    agent_id = getattr(agent, "id", None)
    if row is None or agent_id is None or row.agent_id != agent_id:
        raise Refused(f"order {order_id} does not belong to agent "
                      f"{getattr(agent, 'slug', '?')}; only its owner or an operator may change it")
    return row


def _price_terms(live: dict, changes: dict) -> tuple:
    """(order type, price, trigger) of the new order."""
    otype = str(changes.get("order_type") or live["order_type"]).upper()
    otype = _ORDER_TYPES.get(otype, otype)
    price = float(changes.get("price") or live.get("price") or 0) or None
    trigger = float(changes.get("trigger_price") or live.get("trigger_price") or 0) or None
    if otype in ("MARKET", "SL-M"):
        price = None
    elif price is None:
        raise Refused(f"a {otype} order needs a price; nothing was changed")
    if otype not in ("SL", "SL-M"):
        trigger = None
    elif trigger is None:
        raise Refused(f"a {otype} order needs a trigger price; nothing was changed")
    return otype, price, trigger


def _merge(live: dict, changes: dict, row=None) -> SimpleNamespace:
    """The new order: the broker's fields, our row's identity of the contract
    (not every broker reports it in our words), then the edits."""
    if row is not None:
        ours = {"tradingsymbol": row.symbol, "exchange": row.exchange,
                "transaction_type": row.transaction_type, "product": row.product}
        live = {**live, **{k: v for k, v in ours.items() if v}}
    if missing := [k for k in _NEEDED if not live.get(k)]:
        raise Refused(f"the broker order has no {', '.join(missing)}; nothing was changed")
    otype, price, trigger = _price_terms(live, changes)
    return SimpleNamespace(
        symbol=str(live["tradingsymbol"]), exchange=str(live["exchange"]),
        side=str(live["transaction_type"]).upper(), product=str(live["product"]),
        order_type=otype, price=price, trigger=trigger, tag=live.get("tag"),
        validity=str(changes.get("validity") or live.get("validity") or "DAY"),
        old_price=float(live.get("price") or 0))


async def _position_room(account: str, new) -> "int | None":
    from backend.api.routes.orders_leg_checks import _read_net
    net = await _read_net(SimpleNamespace(
        account=account, symbol=new.symbol, exchange=new.exchange, product=new.product))
    return None if net is None else int(max(0, -net if new.side == "BUY" else net))


async def _close_size(account: str, new, row, pending: int) -> "tuple[int, bool]":
    """(quantity capped at the live position for a close, is it a close)."""
    room = await _position_room(account, new)
    closing = row is not None and (   # a take-profit row carries no intent
        (row.intent or "").lower() == "close" or row.parent_order_id is not None)
    if closing:
        if not room:
            raise Refused("this is a closing order and the position is flat or unreadable")
        return min(pending, room), True
    return pending, bool(room) and pending <= room


def _new_variety(old: str, new) -> str:
    """The replacement's variety: `amo` only while the market is closed."""
    from backend.api.algo.agent_engine import _build_now_ctx, _symbol_exchange_open
    if _symbol_exchange_open(new.exchange, _build_now_ctx(), new.symbol):
        return "regular"
    if old == "amo":
        return "amo"
    raise Refused(f"{new.exchange} is closed; the order was not changed")


async def _check_new_order(broker, account: str, new, pending: int, old_open: int,
                           is_close: bool, variety: str) -> int:
    """Guards for the order about to be placed; its wire quantity."""
    from backend.api.algo.actions_live import _al_modify_resolve_qty
    from backend.api.algo.actions_preflight import run_preflight
    wire = await _al_modify_resolve_qty(broker, pending, new.exchange, new.symbol)
    order = {"exchange": new.exchange, "tradingsymbol": new.symbol, "side": new.side,
             "quantity": pending, "order_type": new.order_type, "product": new.product,
             "price": new.price or 0, "trigger_price": new.trigger or 0, "variety": variety}
    if is_close:
        order["intent"] = "close"
    blocked = (await run_preflight(account, order)).get("blocked") or []
    # The resting order still blocks its margin: ignore a margin shortfall when
    # the new order is no larger than it.
    if pending <= old_open and pending * (new.price or new.old_price) <= old_open * new.old_price:
        blocked = [b for b in blocked if b["code"] not in _MARGIN_CODES]
    if blocked:
        raise Refused("; ".join(b["reason"] for b in blocked) + "; the order was not changed")
    return wire


def _place(broker, new, wire: int, tag, variety: str, is_close: bool) -> str:
    from backend.api.algo import chase
    extra = {k: v for k, v in (("price", new.price), ("trigger_price", new.trigger),
                               ("tag", tag), ("intent", "close" if is_close else None))
             if v is not None}
    return str(broker.place_order(
        variety=variety, exchange=new.exchange, tradingsymbol=new.symbol,
        transaction_type=new.side, quantity=wire, product=new.product,
        order_type=new.order_type, validity=new.validity,
        lot_size=chase._lot_size_sync(new.exchange, new.symbol), **extra))


async def _write_row(row_id: int, **values) -> None:
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import ALGO_ORDER_FINAL_STATUSES, AlgoOrder
    note = values.pop("note")
    async with async_session() as s:
        row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == row_id)
                               .with_for_update())).scalar_one()
        if row.status not in ALGO_ORDER_FINAL_STATUSES:
            for key, value in values.items():
                setattr(row, key, value)
        detail = (row.detail or "").replace(f" · {KILL_INTENT_MARKER}", "")
        detail = detail.replace(f"{PENDING_MARKER} ", "")   # the outcome is recorded here
        if row.status in ALGO_ORDER_FINAL_STATUSES:   # a fast fill got there first
            row.broker_order_id = values.get("broker_order_id") or row.broker_order_id
        row.detail = f"{detail[:200]} · {note}"
        await s.commit()


async def _write_outcome(row, **values) -> bool:
    """`_write_row`, retried. Until it succeeds the modify marker stays (#228)."""
    for attempt in range(_WRITE_TRIES):
        try:
            await _write_row(row.id, **values)
            row._replacement_unwritten = False
            return True
        except Exception as e:
            logger.error(f"row #{row.id}: modify outcome not written: {e}")
            if attempt + 1 < _WRITE_TRIES:
                await asyncio.sleep(_WRITE_WAIT_S)
    return False


async def _mark_replacing(row_id: int, old_id: str) -> None:
    """The replaced id and the marker, in one write that raises: without both,
    a lost outcome write would let the old order's answer end the row (#228)."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == row_id)
                               .with_for_update())).scalar_one()
        ids = json.loads(row.superseded_broker_order_ids_json or "[]")
        if str(old_id) not in ids:
            row.superseded_broker_order_ids_json = json.dumps([*ids, str(old_id)])
        detail = (row.detail or "").replace(f"{PENDING_MARKER} ", "")   # a chase may rewrite it
        row.detail = f"{PENDING_MARKER} {detail}"
        await s.commit()


async def _set_pending(row_id: int, on: bool) -> None:
    """In front: other writers keep only the first 200 characters."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == row_id)
                               .with_for_update())).scalar_one()
        detail = (row.detail or "").replace(f"{PENDING_MARKER} ", "")
        row.detail = f"{PENDING_MARKER} {detail}" if on else detail
        await s.commit()


async def _clear_pending(row_id: int) -> None:
    try:
        await _set_pending(row_id, False)
    except Exception as e:
        logger.warning(f"row #{row_id}: modify marker not cleared: {e}")


def _interrupted(row) -> str:
    """Settle a row whose modify died; what to tell the operator."""
    from backend.api.models import ALGO_ORDER_FINAL_STATUSES
    head = f"A modify of order row #{row.id} was interrupted"
    replaced = str(row.superseded_broker_order_ids_json or "")
    row.detail = row.detail.replace(f"{PENDING_MARKER} ", "")
    # Listed as replaced = the cancel was confirmed and a new order may be out.
    if (row.broker_order_id and f'"{row.broker_order_id}"' in replaced
            and row.status not in ALGO_ORDER_FINAL_STATUSES):
        row.status, row.broker_order_id, row.next_attempt_at = "CANCEL_FAILED", "", None
        row.detail = f"{row.detail[:200]} · {REPLACEMENT_UNCONFIRMED}"
        row.ended_at = datetime.now(timezone.utc)
        return (f"{head}: the old order was cancelled and a replacement may or may not be "
                f"working. Check the order book.")
    return (f"{head}: the old order may or may not have been cancelled and no replacement "
            f"was placed. Check the order book and the position.")


async def alert_interrupted_modifies(session_factory) -> None:
    """At startup: rows whose modify never ended. Alerted once; nothing is placed."""
    from sqlalchemy import select
    from backend.api.models import AlgoOrder
    try:
        async with session_factory() as s:
            rows = (await s.execute(select(AlgoOrder).where(
                AlgoOrder.mode == "live",
                AlgoOrder.detail.contains(PENDING_MARKER)).with_for_update())).scalars().all()
            for row in rows:
                new = SimpleNamespace(symbol=row.symbol, exchange=row.exchange,
                                      side=row.transaction_type)
                _alert(row.account, new, int(row.quantity or 0) - int(row.filled_quantity or 0),
                       None, _interrupted(row))
            await s.commit()
    except Exception as e:
        logger.error(f"interrupted modifies not checked: {e}")


def _alert(account: str, new, pending: int, agent, why: str) -> None:
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        send_order_failure_alert(
            account=account, symbol=new.symbol, exchange=new.exchange, side=new.side,
            qty=pending, mode="live", source="modify-order", error=why,
            agent_id=getattr(agent, "id", None), bypass_gates=True)
    except Exception as e:
        logger.warning(f"modify alert failed: {e}")


async def replace_order(broker, account: str, order_id: str, changes: dict,
                        variety: str = "regular", agent=None) -> str:
    """Cancel `order_id` and place the edited order; the new broker order id.
    `changes`: quantity (contracts, the total of the resting order), price,
    order_type, trigger_price, validity. Raises `Refused`."""
    row = await (require_owner(agent, order_id) if agent is not None else find_row(order_id))
    if row is not None and (row.account != account or row.status not in _LIVE_STATUSES):
        raise Refused(f"order row #{row.id} is {row.status} or on another account; nothing changed")
    current = str((row.broker_order_id if row is not None else None) or order_id)
    async with position_lock(row.account, row.symbol) if row is not None else nullcontext():
        try:
            return await _replace(broker, account, current, row, changes, variety, agent)
        except order_stop.Unconfirmed as e:
            why = (f"Modify of order {current} stopped: {e}. Nothing new was placed; the "
                   f"original may still be working. Check the order book.")
            logger.error(why)
            raise Refused(why) from e


async def _replace(broker, account, current, row, changes, variety, agent) -> str:
    if row is not None:   # the fill baseline, taken before the broker read
        row = await order_stop.fetch_row(row.id)
    baseline = int((row.filled_quantity if row is not None else 0) or 0)
    live = await order_stop.broker_order(account, current)
    if live is None or order_stop.is_terminal(live):
        raise Refused(f"order {current} is "
                      f"{live['status'] if live else 'unreadable'}; nothing was changed")
    new = _merge(live, changes, row)
    old_variety = str(live.get("variety") or variety).lower()   # cancel needs this one
    if old_variety not in _VARIETIES:
        raise Refused(f"a {old_variety} order cannot be replaced; nothing was changed")

    def contracts(snap, key):
        return order_stop.contracts(new.exchange, new.symbol, account, snap.get(key) or 0)

    old_total, old_filled = contracts(live, "quantity"), contracts(live, "filled_quantity")
    total = int(changes.get("quantity") or old_total)
    if total <= old_filled:
        raise Refused(f"{old_filled} already filled, nothing left for quantity {total}")
    pending, is_close = await _close_size(account, new, row, total - old_filled)
    if changes.get("quantity") is not None or changes.get("price") is not None:
        from backend.api.routes.orders_leg_checks import modify_refusal
        if why := await modify_refusal(current, changes.get("quantity"), changes.get("price")):
            raise Refused(why)
    await _check_new_order(broker, account, new, pending, old_total - old_filled, is_close,
                           _new_variety(old_variety, new))

    if row is None:
        return await _stop_and_place(broker, account, current, row, live, new, pending, total,
                                     old_filled, baseline, is_close, old_variety, agent)
    await _set_pending(row.id, True)
    # Cleared on every way out the process survives; a death leaves it for startup.
    try:
        new_id = await _stop_and_place(broker, account, current, row, live, new, pending, total,
                                       old_filled, baseline, is_close, old_variety, agent)
    except Exception:
        if getattr(row, "_replacement_unwritten", False) is not True:
            await _clear_pending(row.id)
        raise
    if getattr(row, "_replacement_unwritten", False) is not True:
        await _clear_pending(row.id)
    return new_id


async def _stop_and_place(broker, account, current, row, live, new, pending, total, old_filled,
                          baseline, is_close, old_variety, agent) -> str:
    """Cancel and confirm the old order, then place what remains."""
    def contracts(snap, key):
        return order_stop.contracts(new.exchange, new.symbol, account, snap.get(key) or 0)

    try:
        if row is None:   # placed outside this app: no row, chase or claim
            gone = await order_stop.cancel_and_confirm(account, current, new.exchange, old_variety)
            newly, filled_total, status = (max(0, contracts(gone, "filled_quantity") - old_filled),
                                           0, str(gone["status"]).upper())
        else:
            stopped = await order_stop.stop_row(row.id, old_variety,
                                                seen=(current, live, baseline))
            newly, filled_total, current, status = (stopped.newly, stopped.filled,
                                                    stopped.order_id or current, stopped.status)
    except Exception as e:
        why = (f"Modify of order {current} not confirmed: {e}. Nothing new was placed; the "
               f"original may still be working, or may have been cancelled. Check the order book.")
        logger.error(why)
        _alert(account, new, pending, agent, why)
        raise Refused(why) from e
    try:
        if status == "COMPLETE":
            raise Refused(f"order {current} filled meanwhile; nothing new was placed")
        return await _place_remainder(broker, account, current, row, new,
                                      total - old_filled - newly, filled_total,
                                      is_close, old_variety, agent)
    finally:
        if row is not None:   # only the hold `stop_row` took: never a running chase's
            from backend.api.algo.chase_state import release_chase_hold
            release_chase_hold(row.id)


async def _place_remainder(broker, account, old_id, row, new, pending, filled, is_close,
                           old_variety, agent) -> str:
    """The old order is confirmed gone: place what remains, or say why not."""
    from backend.api.algo import chase
    from backend.api.algo.fill_baseline import note_before_order
    from backend.api.routes.orders_row_notify import _is_definitive_refusal
    cancelled = f"Order {old_id} was cancelled"

    async def nothing_working(e):
        why = f"{cancelled}; no replacement was placed: {e}. Nothing is working."
        if row is not None:
            try:
                await order_stop.end_row(row.id, old_id, filled, "cancelled by modify, not replaced")
                await _write_outcome(row, note="no replacement")   # clears the markers
            except Exception as x:
                logger.error(f"row #{row.id}: not ended after a refused replacement: {x}")
        _alert(account, new, max(pending, 0), agent, why)
        return Refused(why)

    try:
        if is_close:
            room = await _position_room(account, new)
            if room is None:
                raise Refused("the position could not be re-read")
            pending = min(pending, room)
        if pending <= 0:
            raise Refused("nothing is left to place")
        from backend.api.algo.actions_live import _al_modify_resolve_qty
        wire = await _al_modify_resolve_qty(broker, pending, new.exchange, new.symbol)
        variety = _new_variety(old_variety, new)
        if row is not None:
            await _mark_replacing(row.id, old_id)
        await note_before_order(account, new.symbol)
    except Exception as e:
        raise await nothing_working(e) from e
    tag = f"rq-{row.id}" if row is not None else new.tag
    if row is not None:
        row._replacement_unwritten = True   # from here only a written outcome clears it
    try:
        new_id = await chase._run(_place, broker, new, wire, tag, variety, is_close)
    except Exception as e:
        if _is_definitive_refusal(e):
            raise await nothing_working(e) from e
        why = (f"{cancelled}; the replacement failed without a clear answer and may or may "
               f"not be working: {e}. Check the order book before placing again.")
        if row is not None:   # no id to verify, so the row keeps holding the contract
            await _write_outcome(row, status="CANCEL_FAILED", broker_order_id="",
                                 quantity=filled + pending, filled_quantity=filled,
                                 next_attempt_at=None, note=REPLACEMENT_UNCONFIRMED,
                                 ended_at=datetime.now(timezone.utc))   # starts the no-id grace
        _alert(account, new, pending, agent, why)
        raise Refused(why) from e
    if row is not None and not await _write_outcome(
            row, status="OPEN", broker_order_id=new_id,
            quantity=filled + pending, filled_quantity=filled,
            current_limit=new.price, next_attempt_at=None,
            note=f"modified: {old_id} replaced by {new_id}"):
        _alert(account, new, pending, agent,
               f"Order {new_id} is working but row #{row.id} was not updated. The row holds the "
               f"contract; check the order book.")
    logger.info(f"order {old_id} replaced by {new_id}")
    return new_id
