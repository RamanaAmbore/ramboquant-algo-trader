"""Lot booking, exactly once per filled quantity (#56 G6, #211).
Never imports from orders_helpers at module level.

`AlgoOrder.ledger_booked_qty` / `ledger_booked_value` record what has reached the
lot ledger. Every writer goes through `book_row_fill`, which books only the
difference, under a row lock and in the same transaction as the lot."""
import json
import re
from datetime import datetime, timezone
from types import SimpleNamespace

from backend.shared.order_limits import BROKER_TERMINAL_STATUSES

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.orders")

# HELD and CANCEL_FAILED are not here: the order may still fill.
ENDED_UNFILLED = ("CANCELLED", "UNFILLED", "REJECTED")

_ALERTED: set[tuple] = set()          # (order id, reason)
_SWEEP_AFTER = 0                       # id the next sweep starts after
_SWEEP_MISSES: dict[int, int] = {}
_SWEEP_ALERT_AFTER = 3


def _alert_once(row, why: str) -> None:
    if (row.id, why) in _ALERTED:
        return
    _ALERTED.add((row.id, why))
    logger.warning(f"[LEDGER] order #{row.id}: {why}")
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        send_order_failure_alert(
            account=str(row.account or ""), symbol=str(row.symbol or ""),
            exchange=str(getattr(row, "exchange", "") or ""),
            side=str(row.transaction_type or ""), qty=int(row.quantity or 0),
            mode="live", source="lot-ledger",
            error=f"Order #{row.id}: {why}. Check the strategy lot ledger.",
            bypass_gates=True,
        )
    except Exception as e:
        logger.warning(f"[LEDGER] alert failed for order #{row.id}: {e}")


def fill_in_lots(symbol: str, lot_size_unloaded: bool, filled: int) -> bool:
    """True when a broker fill count is still in lots and so cannot be read as a
    quantity. MCX contracts whose lot really is 1 never enter the lot index, and
    for them lots are contracts."""
    if not (lot_size_unloaded and filled):
        return False
    from backend.api.routes.instruments import _MCX_LOT_OVERRIDES
    return not any(size == 1 and re.match(rf"{name}\d\d", symbol or "")
                   for name, size in _MCX_LOT_OVERRIDES.items())


def snapshot_entry(order) -> dict:
    """One broker order as the truth accessor reads it."""
    filled = int(getattr(order, "filled_quantity", 0) or 0)
    return {
        "status": str(getattr(order, "status", "") or "").upper(),
        "average_price": float(getattr(order, "average_price", 0) or 0),
        "filled_quantity": filled,
        "tag": str(getattr(order, "tag", "") or ""),
        "unverified_fill": fill_in_lots(getattr(order, "tradingsymbol", ""),
                                        getattr(order, "qty_unverified", False) is True, filled),
    }


def _superseded_ids(row) -> list[str]:
    """Broker order ids a chase replaced on this row."""
    raw = getattr(row, "superseded_broker_order_ids_json", None)
    if not isinstance(raw, str) or not raw:
        return []
    try:
        return [str(i) for i in json.loads(raw) or []]
    except (TypeError, ValueError):
        return []


def chased_price(row, order_price: float, prior_qty) -> float:
    """Average over the whole order, given the current broker order's average and
    `row.fill_price` covering the first `prior_qty`. Unchased rows: the broker's."""
    prior_price = float(getattr(row, "fill_price", 0) or 0)
    if not (_superseded_ids(row) and prior_price and prior_qty):
        return order_price
    total, prior = int(row.quantity or 0), int(prior_qty)
    if prior >= total:
        return prior_price
    return (prior * prior_price + (total - prior) * order_price) / total


def stale_price(row) -> bool:
    """A fill completed without a price; `fill_price` covers only the earlier part."""
    return isinstance(getattr(row, "_stale_prior", None), int)


def _remember_fill(row) -> None:
    """The count recorded before a writer stamps the full quantity over it."""
    if not isinstance(getattr(row, "_prior_filled", None), int):
        row._prior_filled = int(getattr(row, "filled_quantity", 0) or 0)


def price_filled_row(row, price) -> None:
    """Set the price of a row just turned FILLED by a postback. Call before
    `filled_quantity` is overwritten with the full quantity."""
    _remember_fill(row)
    recorded = int(getattr(row, "filled_quantity", 0) or 0)
    try:
        value = float(price) if price else 0.0
    except (TypeError, ValueError):
        value = 0.0
    if value > 0:
        row.fill_price = chased_price(row, value, recorded)
    elif 0 < recorded < int(getattr(row, "quantity", 0) or 0) and getattr(row, "fill_price", None):
        row._stale_prior = recorded


async def price_reconciled_fill(session, row, truth) -> None:
    """Price a row the broker read turned FILLED: every order of the chain when
    all are readable, else the current order weighted with the earlier fills."""
    total, chain_price, _ = _chain_fills(row, truth)
    if chain_price and total == int(row.quantity or 0):
        row.fill_price = chain_price
        return
    price_filled_row(row, truth.average_price)
    if stale_price(row):
        from backend.api.routes.orders_fill_price import estimate_missing_fill_price
        await estimate_missing_fill_price(session, row)


def _target_qty(row) -> int:
    """Quantity the ledger must hold for this row now; 0 while it can still fill."""
    status = str(getattr(row, "status", "FILLED") or "")
    if status == "FILLED":
        return int(row.quantity or 0)
    if status in ENDED_UNFILLED:
        return int(getattr(row, "filled_quantity", 0) or 0)
    return 0


def _created_today(row) -> bool:
    """The row belongs to the session today's order book covers."""
    from backend.api.algo.expiry_freeze import session_date_of
    created = getattr(row, "created_at", None)
    return bool(created) and session_date_of(created) == session_date_of(datetime.now(timezone.utc))


def _report_unchecked(row, book) -> None:
    """A filled chased row with a chain order missing from the book or still
    live: what traded cannot be compared with the row. Past days are not in
    today's book, so they are left quiet."""
    if book is None or row.status != "FILLED" or not _created_today(row):
        return
    _, missing = _chain_entries(row, book)
    # The current order may just lag its own fill, so only replaced ids count as live.
    live = any(book[i].get("status") not in BROKER_TERMINAL_STATUSES
               for i in _superseded_ids(row) if i in book and i != str(row.broker_order_id))
    if missing or live:
        _alert_once(row, "it is marked FILLED but a replaced order is missing from the broker's "
                         "book or still live, so what traded cannot be checked")


def _chain_proven(row, book) -> bool:
    """Positive proof that the chain is every order this row placed. An id can
    be lost (a restart, a failed write), so the chain alone proves nothing: the
    row is from today's book, its current order is COMPLETE with a fill, every
    chain order carries the row's tag, and no other order with that tag traded
    or can still trade."""
    if not _created_today(row):
        return False
    current = book.get(str(row.broker_order_id or "")) or {}
    if current.get("status") != "COMPLETE" or not current.get("filled_quantity"):
        return False
    chain, tag = set(_superseded_ids(row)) | {str(row.broker_order_id)}, f"rq-{row.id}"
    for order_id, entry in book.items():
        if order_id in chain:
            if entry.get("tag") != tag:
                return False
        elif entry.get("tag") == tag and (
                entry.get("filled_quantity") or entry.get("unverified_fill")
                or entry.get("status") not in BROKER_TERMINAL_STATUSES):
            return False
    return True


def _confirmed_traded(row, book) -> "int | None":
    """What a chased row traded, only when the broker confirms less than the row
    quantity: every order of the chain read, ended and counted in contracts, and
    the chain proven complete. A modify can change the row while the chase keeps
    its own size."""
    entries, missing = _chain_entries(row, book)
    if not entries or missing or any(
            e.get("status") not in BROKER_TERMINAL_STATUSES for e in entries):
        return None
    quantity = int(row.quantity or 0)
    unstamped = SimpleNamespace(
        quantity=quantity, filled_quantity=0, broker_order_id=row.broker_order_id,
        superseded_broker_order_ids_json=row.superseded_broker_order_ids_json)
    traded, _, why = _chain_fills(unstamped, SimpleNamespace(filled_quantity=0, book=book))
    if why:
        _alert_once(row, f"it is marked FILLED for {quantity} but {why}")
        return None
    if not 0 < traded < quantity:
        return None
    if not _chain_proven(row, book):
        _alert_once(row, f"it is marked FILLED for {quantity} but only {traded} is seen on its "
                         f"orders, and they cannot be shown to be all of them")
        return None
    recorded = int(getattr(row, "_prior_filled", 0) or 0)
    booked = int(getattr(row, "ledger_booked_qty", 0) or 0)
    if traded < max(recorded if recorded < quantity else 0, booked):
        _alert_once(row, f"it is marked FILLED for {quantity} but the broker's orders "
                         f"show {traded}, less than already recorded")
        return None
    return traded


def trim_to_traded(row, book) -> None:
    """Make a FILLED row carry what the broker says traded, when that is less."""
    if str(getattr(row, "status", "")) != "FILLED":
        return
    _remember_fill(row)
    traded = _confirmed_traded(row, book)
    if traded is None:
        return
    quantity = int(row.quantity or 0)
    _alert_once(row, f"it was marked FILLED for {quantity} but the broker traded {traded}; "
                     f"the row now says {traded}")
    entries, _ = _chain_entries(row, book)
    row.fill_price = _entries_price(entries, traded) or row.fill_price
    row.detail = (row.detail or "")[:180] + f" · row said {quantity}, broker traded {traded}"
    row.quantity = row.filled_quantity = traded


async def _fresh_book() -> dict:
    """The broker's order book, not the cached copy."""
    from backend.api.cache import invalidate
    from backend.api.routes.orders_helpers import _broker_order_snapshot
    invalidate("orders")
    return await _broker_order_snapshot()


async def _chain_book(row, memo: dict) -> "dict | None":
    """A fresh order book for a FILLED row with replaced orders, else None.
    Read before the row lock, never under it, and once per `memo`."""
    if not (str(getattr(row, "status", "")) == "FILLED" and _superseded_ids(row)
            and getattr(row, "fill_price", None)):
        return None
    if "book" not in memo:
        memo["book"] = await _fresh_book()
    return memo["book"]


async def book_row_fill(session, row, record_fn=None, memo: "dict | None" = None) -> int:
    """Book the not-yet-booked part of `row`'s fill. Returns the quantity booked.
    The caller commits. A failure leaves the counter unchanged, so the next
    pass retries."""
    if not getattr(row, "strategy_id", None):
        return 0
    if str(getattr(row, "mode", "live") or "live") != "live":
        return 0
    if _target_qty(row) <= int(getattr(row, "ledger_booked_qty", 0) or 0):
        return 0
    if record_fn is None:
        from backend.api.algo.lot_ledger import record_fill as record_fn
    from backend.api.routes.orders_postback import _pb_ledger_fill_args
    row_id = row.id
    chain_book = await _chain_book(row, {} if memo is None else memo)
    try:
        async with session.begin_nested():
            await session.refresh(row, with_for_update=True)
            trim_to_traded(row, chain_book)
            _report_unchecked(row, chain_book)
            booked = int(getattr(row, "ledger_booked_qty", 0) or 0)
            value = float(getattr(row, "ledger_booked_value", 0) or 0)
            target = _target_qty(row)
            delta, avg = target - booked, float(row.fill_price or 0)
            if delta <= 0 or avg <= 0:
                return 0
            # `fill_price` is the average of all fills; price only the new part.
            price = (target * avg - value) / delta
            price = round(price, 4) if price > 0 else avg
            args = {**_pb_ledger_fill_args(row), "qty": delta, "fill_price": price}
            # The order's own intent, else what its first booking did, so a
            # later fill never flips. Neither known: the ledger detects it.
            known = getattr(row, "ledger_booked_close", None)
            if str(getattr(row, "intent", "") or "").lower() == "close":
                args["is_close_intent"] = True
            elif isinstance(known, bool):
                args["is_close_intent"] = known
            result = await record_fn(session, **args)
            if isinstance(result, dict) and result.get("action") in ("open", "close"):
                row.ledger_booked_close = result["action"] == "close"
            row.ledger_booked_qty = target
            row.ledger_booked_value = value + delta * price
        return delta
    except Exception as e:
        logger.warning(f"[LEDGER] lot write failed for order #{row_id}: {e}")
        return 0


def _chain_entries(row, book) -> "tuple[list[dict], int]":
    """(usable broker entries for the row's order ids, ids without one). Only a
    row with replaced ids has a chain."""
    replaced = _superseded_ids(row)
    if not replaced or book is None:
        return [], 0
    ids = set(replaced) | {str(row.broker_order_id or "")} - {""}
    seen = [book[i] for i in ids if i in book and not book[i].get("unverified_fill")]
    return seen, len(ids) - len(seen)


def _entries_price(entries: list, filled: int) -> "float | None":
    """Average price of `filled`, only when every filled entry has one."""
    if not filled or not all(e.get("average_price") for e in entries if e.get("filled_quantity")):
        return None
    return sum(int(e.get("filled_quantity") or 0) * float(e.get("average_price") or 0)
               for e in entries) / filled


def _chain_fills(row, truth) -> "tuple[int, float | None, str]":
    """(filled quantity, average price or None, why it may be short).

    Never derived from order sizes: a modify or a re-sized replacement makes
    that wrong. It is the largest of the recorded count, the broker's count for
    the order read, and the sum of the broker's counts over every order id of
    the row. Each is a lower bound."""
    quantity = int(row.quantity or 0)
    entries, missing = _chain_entries(row, getattr(truth, "book", None))
    summed = sum(int(e.get("filled_quantity") or 0) for e in entries)
    why = ""
    if quantity and summed > quantity:
        summed, why = 0, "the broker's fills add up to more than the order"
    total = max(int(getattr(row, "filled_quantity", 0) or 0),
                int(truth.filled_quantity or 0), summed)
    total = min(total, quantity) if quantity else total
    if not why and missing and total < quantity:
        why = "a replaced order is missing from the broker's book"
    return total, _entries_price(entries, summed) if summed == total else None, why


async def book_partial_fill(_s, row, truth) -> None:
    """#56 G6: a part-filled order that ended CANCELLED/UNFILLED/REJECTED still
    moved the position. Record the broker's filled quantity (never lowering a
    recorded one) and book whatever the ledger does not hold yet."""
    # Re-read under the lock: the caller's copy may predate a broker await.
    await _s.refresh(row, with_for_update=True)
    if str(row.status) not in ENDED_UNFILLED:
        return
    recorded = int(getattr(row, "filled_quantity", 0) or 0)
    total, chain_price, why = _chain_fills(row, truth)
    if why:
        _alert_once(row, f"filled quantity may be under-counted: {why}")
    if total <= 0:
        return
    avg = float(truth.average_price or 0)
    if total > recorded:
        prior = float(row.fill_price or 0)
        if avg and prior and recorded and _superseded_ids(row):
            avg = (recorded * prior + (total - recorded) * avg) / total
        if chain_price or avg:
            row.fill_price = chain_price or avg
        row.filled_quantity = total
    elif (chain_price or avg) and not row.fill_price:
        row.fill_price = chain_price or avg
    await _s.commit()
    await book_row_fill(_s, row)
    await _s.commit()


async def book_if_already_ended(_s, row, truth) -> None:
    """The broker read matches what the row already says, but an earlier writer
    may have ended it without booking its fill (#211)."""
    if row.status in ENDED_UNFILLED and truth.algo_status != "FILLED" and truth.filled_quantity:
        await book_partial_fill(_s, row, truth)


def _alert_unreadable(row, truth) -> None:
    """A placed order whose fills cannot be read after its cancel."""
    if not truth.available and (row.broker_order_id or _superseded_ids(row)):
        _alert_once(row, "the broker's order book could not be read after the cancel; "
                         "a part fill may not be booked")


async def settle_cancelled(row_ids: list, order_ids: list) -> list:
    """After a manual cancel or a cancel-all. Neither writes the row itself, so
    reconcile the live rows from one fresh broker read, then book ended ones.
    A running chase keeps its own row. Never raises: the cancel has happened.
    Returns the broker ids the book shows cancelled with nothing filled."""
    row_ids = [i for i in row_ids if isinstance(i, int)]
    order_ids = [str(i) for i in order_ids if i]
    unfilled: list = []
    if not (row_ids or order_ids):
        return unfilled
    try:
        from sqlalchemy import or_, select
        from backend.api.algo.order_poll import reconcile_row_and_followup
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        from backend.api.routes.orders_helpers import get_broker_order_truth
        async with async_session() as s:
            rows = (await s.execute(select(AlgoOrder).where(
                or_(AlgoOrder.id.in_(row_ids), AlgoOrder.broker_order_id.in_(order_ids)),
                AlgoOrder.mode == "live", AlgoOrder.status.in_(("OPEN", "CANCEL_FAILED")),
            ))).scalars().all()
        if rows:
            book = await _fresh_book()
        for row in rows:
            truth = await get_broker_order_truth(row.broker_order_id, book)
            if truth.algo_status == "CANCELLED" and not (truth.filled_quantity or row.filled_quantity):
                unfilled.append(str(row.broker_order_id))
            if row.strategy_id:
                _alert_unreadable(row, truth)
            await reconcile_row_and_followup(row, book, source="cancel", fire_alert=False)
    except Exception as e:
        logger.warning(f"[LEDGER] reconcile after cancel failed for {row_ids}: {e}")
    await settle_ended_orders(row_ids, *order_ids)
    return unfilled


async def settle_ended_orders(row_ids: "list[int]", *broker_order_ids: str) -> None:
    """After an operator or agent cancel: read the broker's fill count for the
    cancelled rows and book it. Best effort; the sweep retries the booking."""
    order_ids = [i for i in broker_order_ids if i]  # `== None` would match every row without an id
    if not (row_ids or order_ids):
        return
    try:
        from sqlalchemy import or_, select
        from backend.api.cache import invalidate
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        from backend.api.routes.orders_helpers import (
            _broker_order_snapshot, get_broker_order_truth,
        )
        wanted = [AlgoOrder.id.in_(row_ids)]
        if order_ids:
            wanted.append(AlgoOrder.broker_order_id.in_(order_ids))
        async with async_session() as s:
            ids = (await s.execute(select(AlgoOrder.id).where(
                or_(*wanted), AlgoOrder.mode == "live",
                AlgoOrder.strategy_id.is_not(None),
                AlgoOrder.status.in_(ENDED_UNFILLED),
            ))).scalars().all()
        if not ids:
            return
        invalidate("orders")
        snapshot = await _broker_order_snapshot()      # before any row is held
        for row_id in ids:
            async with async_session() as s:
                row = (await s.execute(select(AlgoOrder).where(
                    AlgoOrder.id == row_id).with_for_update())).scalar_one_or_none()
                if row is None or row.status not in ENDED_UNFILLED:
                    continue
                truth = await get_broker_order_truth(row.broker_order_id, snapshot)
                _alert_unreadable(row, truth)
                await book_partial_fill(s, row, truth)
    except Exception as e:
        logger.warning(f"[LEDGER] settle after cancel failed for {row_ids}: {e}")


async def sweep_unbooked_fills(limit: int = 50) -> int:
    """Book ended live rows whose recorded fill is ahead of the ledger: any
    writer that ended a row without booking, and any failed booking.
    Never raises: the order-poll cycle it runs in must carry on."""
    try:
        return await _sweep_rows(limit)
    except Exception as e:
        logger.warning(f"[LEDGER] unbooked-fill sweep failed: {e}")
        return 0


async def _sweep_rows(limit: int) -> int:
    """One page in id order, continuing where the last one stopped, so rows
    that cannot book never keep later rows waiting."""
    global _SWEEP_AFTER
    from sqlalchemy import and_, or_, select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    booked = AlgoOrder.ledger_booked_qty
    async with async_session() as s:
        ids = (await s.execute(select(AlgoOrder.id).where(
            AlgoOrder.mode == "live", AlgoOrder.strategy_id.is_not(None),
            AlgoOrder.id > _SWEEP_AFTER,
            or_(and_(AlgoOrder.status == "FILLED", booked < AlgoOrder.quantity),
                and_(AlgoOrder.status.in_(ENDED_UNFILLED),
                     booked < AlgoOrder.filled_quantity)),
        ).order_by(AlgoOrder.id).limit(limit))).scalars().all()
    _SWEEP_AFTER = ids[-1] if len(ids) == limit else 0
    done, memo = 0, {}
    for row_id in ids:
        async with async_session() as s:
            row = await s.get(AlgoOrder, row_id)
            if await book_row_fill(s, row, memo=memo):
                done += 1
                _SWEEP_MISSES.pop(row_id, None)
            else:
                _SWEEP_MISSES[row_id] = _SWEEP_MISSES.get(row_id, 0) + 1
                if _SWEEP_MISSES[row_id] >= _SWEEP_ALERT_AFTER:
                    await s.refresh(row)
                    _alert_once(row, "its fill cannot be booked (no price, or the "
                                     "ledger write keeps failing)")
            await s.commit()
    return done
