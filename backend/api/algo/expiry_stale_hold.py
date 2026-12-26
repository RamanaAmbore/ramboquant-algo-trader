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
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

SUPERSEDED_MARK = "system-cancelled: superseded by close cycle"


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


async def _system_cancel(row_id: int, status: str, note: str) -> bool:
    """Guarded: only a row still in `status` (and never placed) is cancelled,
    so a release that won the race keeps its row."""
    from sqlalchemy import func, update
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        res = await s.execute(
            update(AlgoOrder)
            .where(AlgoOrder.id == row_id, AlgoOrder.status == status,
                   func.coalesce(AlgoOrder.broker_order_id, "") == "")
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
