"""A stale HELD expiry close never blocks the leg (#110 D5).

Three cases left a leg with a row that could not release and, being
"in flight", stopped the next cycle from staging it:

  shrunk     the position got smaller (same sign) while the row was HELD, so
             the release's position check refused it for ever. The row is cut
             to the live |net| and released.
  stuck      a cycle 1 row still HELD when cycle 2 stages (its price check or
             position check kept failing), or a CANCEL_FAILED row that never
             got a broker order id (nothing rests at the broker). Cycle 2
             system-cancels it and stages the leg again under its own policy.

  second     (#112 a) the same shrink in the row's SECOND hold: a close that
             was released, rejected twice on price and held again is released
             by `release_repeated_rejection_hold`, whose own position check
             refused a smaller position the same way. Cycle 2 cannot supersede
             that row (it carries a broker order id), so the release cuts it.

A system cancel here never carries the operator's cancel mark, so it does not
suppress re-staging (`expiry_operator_cancel`).
"""

from __future__ import annotations

from datetime import datetime

from backend.api.algo.expiry_close_resume import is_expiry_close_row
from backend.shared.order_limits import BROKER_TERMINAL_STATUSES
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

SUPERSEDED_MARK = "system-cancelled: superseded by close cycle"
WITHDRAWN_MARK = "system-cancelled: the position no longer needs this close"


def shrunk_quantity(side: str, held_qty: int, net: int) -> int | None:
    """|net| when the position still needs the same closing side but is
    smaller than the held quantity; None otherwise (flat, flipped, or not
    smaller: those keep the normal refusal)."""
    same_sign = net > 0 if (side or "").upper() == "SELL" else net < 0
    return abs(net) if same_sign and 0 < abs(net) < int(held_qty) else None


async def shrink_or_refuse(row, net, why: str) -> dict | None:
    """Result for `_release_verify_position` after a position mismatch on a
    non-flat book: None lets the release go on with the row cut to |net|
    (expiry close only); otherwise the refusal that keeps the row HELD."""
    new_qty = shrunk_quantity(row.transaction_type, int(row.quantity), int(net or 0)) \
        if is_expiry_close_row(row) else None
    if new_qty is None:
        return {"ok": False, "reason": why, "status": "HELD"}
    old = int(row.quantity)
    row.quantity = new_qty
    row.detail = f"{row.detail or ''} · quantity cut {old} to {new_qty} (position shrank)"
    logger.warning(f"[EXPIRY-HOLD] order {row.id} {row.symbol}: position shrank, releasing "
                   f"{new_qty} of the held {old}")
    try:
        from backend.api.algo.order_events import write_event
        await write_event(row.id, "held", f"Held quantity cut {old} to {new_qty}: position shrank",
                          {"old_qty": old, "new_qty": new_qty})
    except Exception as e:
        logger.warning(f"[EXPIRY-HOLD] order {row.id}: shrink event not written: {e}")
    return None


async def shrink_rejection_hold(row, remaining: int, verify) -> bool:
    """True when a repeated-rejection hold of an expiry close was cut to the
    live net and may be released: the position still needs the same closing
    side but is smaller than what the row has left to fill. `verify` is
    `order_release._verify_close_still_valid_with_net` (fresh, fail-closed
    read: stale data, a flat or a flipped position never cut the row)."""
    if not is_expiry_close_row(row):
        return False
    _ok, _why, net = await verify(row.account, row.symbol, row.exchange,
                                  row.transaction_type, remaining)
    left = shrunk_quantity(row.transaction_type, remaining, int(net or 0))
    if left is None:
        return False
    old, new_qty = int(row.quantity), int(row.quantity) - remaining + left
    row.quantity = new_qty
    row.detail = f"{row.detail or ''} · quantity cut {old} to {new_qty} (position shrank)"
    logger.warning(f"[EXPIRY-HOLD] order {row.id} {row.symbol}: position shrank in the rejection "
                   f"hold, resuming {left} of the {remaining} left")
    try:
        from backend.api.algo.order_events import write_event
        await write_event(row.id, "held", f"Held quantity cut {old} to {new_qty}: position shrank",
                          {"old_qty": old, "new_qty": new_qty})
    except Exception as e:
        logger.warning(f"[EXPIRY-HOLD] order {row.id}: shrink event not written: {e}")
    return True


def stale_rows(rows, legs, cycle: int, close_utc: datetime) -> list:
    """Rows of the legs about to be staged in `cycle` that would block it:
    HELD rows staged in an earlier cycle, and CANCEL_FAILED rows without a
    broker order id."""
    from backend.api.algo.expiry_cycles import _leg_key, cycle_of_instant
    keys = {_leg_key(p) for p in legs}
    out = []
    for r in rows:
        if (r.account, r.symbol, r.transaction_type) not in keys:
            continue
        status = (r.status or "").upper()
        earlier = (cycle_of_instant(r.created_at, close_utc) or 0) < cycle
        if (status == "HELD" and earlier) or \
                (status == "CANCEL_FAILED" and not (r.broker_order_id or "")):
            out.append(r)
    return out


async def _system_cancel(row_id: int, status: str, note: str, broker_id: str = "") -> bool:
    """Guarded: only a row still in `status` with this broker order id (empty:
    never placed) is cancelled, so a release that won the race keeps its row."""
    from sqlalchemy import func, update
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        res = await s.execute(
            update(AlgoOrder)
            .where(AlgoOrder.id == row_id, AlgoOrder.status == status,
                   func.coalesce(AlgoOrder.broker_order_id, "") == broker_id)
            .values(status="CANCELLED", hold_json=None,
                    detail=func.concat(func.coalesce(AlgoOrder.detail, ""), f" · {note}")))
        await s.commit()
    return bool(res.rowcount)


async def supersede_stale_rows(rows, legs, cycle: int, close_utc: datetime, *,
                               cancel=None) -> list[int]:
    """System-cancel the stale rows of `legs` before `cycle` stages them.
    Returns the ids cancelled. A failure is logged and never stops staging
    (the in-flight guard then keeps the old row, as before)."""
    done: list[int] = []
    for r in stale_rows(rows, legs, cycle, close_utc):
        note = f"{SUPERSEDED_MARK} {cycle} (was {r.status})"
        try:
            if await (cancel or _system_cancel)(r.id, (r.status or "").upper(), note):
                done.append(r.id)
                logger.warning(f"[EXPIRY-CYCLE] order {r.id} {r.symbol}: {note}")
        except Exception as e:
            logger.error(f"[EXPIRY-CYCLE] order {r.id}: could not supersede stale row: {e}")
    return done


async def broker_order_state(row) -> str:
    """Broker status of the row's recorded order (read only); "" when not readable."""
    try:
        from backend.api.algo.chase import _order_status, _run
        st = await _run(_order_status, row.account, str(row.broker_order_id)) or {}
        return str(st.get("status") or "").upper()
    except Exception as e:
        logger.warning(f"[EXPIRY-HOLD] order {row.id}: broker order status not read: {e}")
        return ""


def is_dead_order(state: str) -> bool:
    """The broker order ended without filling: it can never trade again. An
    unreadable, working or completed order is not dead."""
    return state in BROKER_TERMINAL_STATUSES - {"COMPLETE"}


async def _cancel_and_note(row_id: int, note: str, cancel=None, broker_id: str = "") -> bool:
    """`_system_cancel` of a HELD row plus its order event."""
    extra = (broker_id,) if broker_id else ()
    if not await (cancel or _system_cancel)(row_id, "HELD", note, *extra):
        return False
    try:
        from backend.api.algo.order_events import write_event
        await write_event(row_id, "cancelled", note, {"actor": "system"})
    except Exception as e:
        logger.warning(f"[EXPIRY-HOLD] order {row_id}: cancel event not written: {e}")
    return True


async def supersede_earlier_cycle_holds(agent, exchange: str, cycle: int, close_utc: datetime, *,
                                        fetch_rows=None, cancel=None,
                                        state_of=None) -> list[int]:
    """When `cycle` runs, every HELD close of `exchange` staged before it is
    cancelled, whether or not the leg is staged again; one whose broker order may
    still be live is kept. `rows` are the close agents' own. Never raises."""
    from backend.api.algo.expiry_cycles import _fetch_agent_rows, cycle_of_instant
    from backend.shared.helpers.session_anchor import session_anchor
    done: list[int] = []
    try:
        rows = await (fetch_rows or _fetch_agent_rows)(
            getattr(agent, "id", None), session_anchor(close_utc))
        for r in rows:
            if (r.status or "").upper() != "HELD" or (r.exchange or "").upper() != exchange \
                    or (cycle_of_instant(r.created_at, close_utc) or 0) >= cycle:
                continue
            broker_id = r.broker_order_id or ""
            if broker_id and not is_dead_order(await (state_of or broker_order_state)(r)):
                logger.warning(f"[EXPIRY-CYCLE] order {r.id} {r.symbol}: held close kept, "
                               f"its broker order may still be live")
                continue
            note = f"{SUPERSEDED_MARK} {cycle} (was HELD)"
            if await _cancel_and_note(r.id, note, cancel, broker_id):
                done.append(r.id)
                r.status = "CANCELLED"   # the caller's rows follow the DB
                logger.warning(f"[EXPIRY-CYCLE] order {r.id} {r.symbol}: {note}")
    except Exception as e:
        logger.error(f"[EXPIRY-CYCLE] {exchange}: earlier holds not superseded: {e}")
    return done


def _held_needs(engine) -> "dict[tuple, int] | None":
    """(account, symbol, side) -> quantity still to close; 0 for a flat symbol.
    None when nothing may be withdrawn: a position frame is not a fresh broker
    read. An account with a leg of unknown moneyness, and a symbol the scan did
    not classify, are absent (unknown is never "not needed")."""
    from backend.api.algo.expiry_frame_flags import degraded_frames
    frames = getattr(engine, "_position_frames", None) or []
    if not frames or degraded_frames(frames):
        return None
    legs = list(engine.state.positions or [])
    unknown = {p.account for p in legs if p.moneyness == "UNKNOWN"}
    needs: dict[tuple, int] = {}
    for df in frames:
        if df.empty:
            continue
        for account, symbol, qty in zip(df["account"], df["tradingsymbol"], df["quantity"]):
            if int(qty) == 0 and account not in unknown:
                needs[(account, symbol, "BUY")] = needs[(account, symbol, "SELL")] = 0
    for p in legs:
        if p.account in unknown:
            continue
        residual = int(p.residual_qty) if p.needs_close else 0
        if not p.needs_close and p.moneyness in ("OTM", "ATM") and p.quantity:
            # Still open, only the price moved: a waiting close on that side stays.
            needs[(p.account, p.tradingsymbol, "BUY" if p.quantity > 0 else "SELL")] = 0
            continue
        needs[(p.account, p.tradingsymbol, "SELL")] = max(residual, 0)
        needs[(p.account, p.tradingsymbol, "BUY")] = max(-residual, 0)
    return needs


async def _resize_held(row_id: int, quantity: int, note: str) -> bool:
    """Guarded like `_system_cancel`: only a HELD row never sent to the broker."""
    from sqlalchemy import func, update
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        res = await s.execute(
            update(AlgoOrder)
            .where(AlgoOrder.id == row_id, AlgoOrder.status == "HELD",
                   func.coalesce(AlgoOrder.broker_order_id, "") == "")
            .values(quantity=quantity,
                    detail=func.concat(func.coalesce(AlgoOrder.detail, ""), f" · {note}")))
        await s.commit()
    return bool(res.rowcount)


def _unsent_close_holds(rows, exchanges) -> list:
    """HELD expiry closes never sent to the broker, newest first."""
    held = [r for r in rows if (r.status or "").upper() == "HELD" and not r.broker_order_id
            and (r.exchange or "").upper() in exchanges and is_expiry_close_row(r)]
    return sorted(held, key=lambda r: r.id, reverse=True)


async def withdraw_unneeded_holds(engine, rows, exchanges, *, cancel=None, resize=None) -> list[int]:
    """Bring the waiting (HELD) closes in line with the plan just derived from
    the live positions: cancel what is not needed, cut what is too large, per
    account. Returns the ids changed. Never raises."""
    changed: list[int] = []
    try:
        needs = _held_needs(engine)
        for row in _unsent_close_holds(rows, exchanges) if needs is not None else []:
            key = (row.account, row.symbol, row.transaction_type)
            if key not in needs:
                continue
            left = needs[key]
            needs[key] = max(left - int(row.quantity), 0)
            if left == 0:
                done = await (cancel or _system_cancel)(row.id, "HELD", WITHDRAWN_MARK)
            elif left < int(row.quantity):
                done = await (resize or _resize_held)(
                    row.id, left, f"quantity cut {row.quantity} to {left} (position changed)")
            else:
                continue
            if done:
                changed.append(row.id)
                logger.warning(f"[EXPIRY-HOLD] order {row.id} {row.symbol}: held close "
                               f"{row.quantity}, now needed {left}")
    except Exception as e:
        logger.error(f"[EXPIRY-HOLD] held closes not reconciled: {e}")
    return changed


async def reconcile_held_closes(agent, engine, exchanges) -> list[int]:
    """`withdraw_unneeded_holds` over this session's close rows."""
    from datetime import timezone
    from backend.api.algo.expiry_cycles import _fetch_agent_rows, _stage_lock
    since = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        async with _stage_lock():
            rows = await _fetch_agent_rows(getattr(agent, "id", None), since)
            return await withdraw_unneeded_holds(engine, rows, set(exchanges))
    except Exception as e:
        logger.error(f"[EXPIRY-HOLD] held closes not reconciled: {e}")
        return []
