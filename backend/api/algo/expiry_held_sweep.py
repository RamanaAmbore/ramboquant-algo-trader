"""No order stays HELD once its market has closed (#181).

Every HELD row, of any hold category, is cancelled with a reason when a session
close of its exchange has passed since it was staged, or while the market is
closed. The second test also clears rows staged after the close; the first one
also clears rows stranded by a restart. Nothing is sent to the broker. A row
with a broker order id (a repeated-rejection hold) is cancelled only when the
broker says that order was rejected, cancelled or expired; otherwise it is kept
and listed in the post-close message (`kept_note`). A released row is no longer
HELD, so the cancel cannot touch it, and a cancelled row cannot be released.

A schedule that is not loaded is never a close (the sweep does nothing), neither
is a restart, and on a weekday nothing between the session reset (08:00 IST) and
the exchange's own close counts as closed, whatever a gate says.
"""

from __future__ import annotations

import time as time_mod
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

CLOSED_MARK = "system-cancelled: market closed"
IST = ZoneInfo("Asia/Kolkata")
_LOOKAHEAD_DAYS = 7
_RECHECK_S = 300.0                       # a kept row's broker order is asked again after this
_KEPT_AT: dict[int, float] = {}


def session_close_utc(exchange: str, day: date) -> "datetime | None":
    """Close of `exchange` on `day`: a special session row wins, else the schedule."""
    from backend.api.algo.expiry_cycle_offsets import _special_session_rows
    from backend.shared.helpers.date_time_utils import close_time_for_exchange
    closes = [r.close_time for r in _special_session_rows(exchange, day) if r.close_time]
    if closes:
        close = max(closes)
    else:
        hm = close_time_for_exchange(exchange, day)
        if hm is None:
            return None
        close = time(*hm)
    return datetime.combine(day, close, tzinfo=IST).astimezone(timezone.utc)


def passed_close(row, now_utc: datetime, close_of=session_close_utc) -> "date | None":
    """Day of the first close after the row was staged, once it has passed."""
    created = getattr(row, "created_at", None)
    if created is None:
        return None
    created = created if created.tzinfo else created.replace(tzinfo=timezone.utc)
    first = created.astimezone(IST).date()
    for n in range(_LOOKAHEAD_DAYS):
        day = first + timedelta(days=n)
        close = close_of(row.exchange, day)
        if close is not None and close > created:
            return day if close <= now_utc else None
    return None


async def closed_now(exchange: str, symbol: str, now_utc: datetime,
                     close_of=session_close_utc) -> bool:
    """Outside the session hours of `exchange` AND the release gate says closed."""
    from backend.api.algo.order_release_gate import closed_exchange_reason
    from backend.shared.helpers import market_times as _mt
    now = now_utc.astimezone(IST)
    close = close_of(exchange, now.date())
    if close is None:
        return False      # an exchange with no known session is never "closed"
    if now.weekday() < 5 and now.time() >= _mt.SESSION_RESET and now_utc < close:
        return False
    return await closed_exchange_reason(exchange, symbol) is not None


async def _fetch_held_rows() -> list:
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        return list((await s.execute(select(AlgoOrder).where(
            AlgoOrder.status == "HELD"))).scalars().all())


async def _reason(row, now_utc: datetime, close_of, closed) -> str | None:
    day = passed_close(row, now_utc, close_of)
    if day is not None:
        return f"{CLOSED_MARK} ({row.exchange} close of {day:%d %b} passed)"
    if await closed(row.exchange, row.symbol, now_utc, close_of):
        return f"{CLOSED_MARK} ({row.exchange} is closed)"
    return None


async def _may_be_live(row, state_of) -> bool:
    """True keeps the row: it has a broker order that is not confirmed dead."""
    from backend.api.algo.expiry_stale_hold import is_dead_order
    if not row.broker_order_id:
        return False
    if time_mod.monotonic() - _KEPT_AT.get(row.id, -_RECHECK_S) < _RECHECK_S:
        return True
    state = await state_of(row)
    if is_dead_order(state):
        return False
    _KEPT_AT[row.id] = time_mod.monotonic()
    logger.warning(f"[HELD-SWEEP] order {row.id} {row.symbol}: kept HELD, broker order "
                   f"{state or 'state not readable'}")
    return True


async def sweep_held_rows(now_utc: datetime | None = None, *, fetch_rows=None, cancel=None,
                          close_of=session_close_utc, closed=closed_now,
                          state_of=None) -> list[int]:
    """One pass; returns the ids cancelled. One bad row never stops the rest."""
    from backend.api.algo.expiry_stale_hold import _cancel_and_note, broker_order_state
    from backend.api.helpers import exchange_clock
    now_utc = now_utc or datetime.now(timezone.utc)
    await exchange_clock.refresh()
    done: list[int] = []
    if not exchange_clock._CACHE:
        return done
    for row in await (fetch_rows or _fetch_held_rows)():
        if row.status != "HELD":
            continue
        try:
            note = await _reason(row, now_utc, close_of, closed)
            if not note or await _may_be_live(row, state_of or broker_order_state):
                continue
            if await _cancel_and_note(row.id, note, cancel, row.broker_order_id or ""):
                done.append(row.id)
                logger.warning(f"[HELD-SWEEP] order {row.id} {row.symbol}: {note}")
        except Exception as e:
            logger.error(f"[HELD-SWEEP] order {row.id} not checked: {e}")
    return done


async def kept_note(exchange: str, *, fetch_rows=None, state_of=None) -> str:
    """Post-close message lines: the HELD rows of `exchange` (MCX, or NFO for
    every other one) that are not cleared because their broker order may be live."""
    from backend.api.algo.expiry_stale_hold import broker_order_state, is_dead_order
    from backend.shared.helpers.utils import mask_account
    lines = []
    for row in await (fetch_rows or _fetch_held_rows)():
        if row.status != "HELD" or not row.broker_order_id \
                or ("MCX" if (row.exchange or "").upper() == "MCX" else "NFO") != exchange:
            continue
        state = await (state_of or broker_order_state)(row)
        if not is_dead_order(state):
            lines.append(f"  {mask_account(row.account)} {row.transaction_type} {int(row.quantity)} "
                         f"{row.symbol} order #{row.id}: broker order {state or 'state not readable'}")
    if not lines:
        return ""
    return "\n".join(["Held order(s) not cleared, the broker order may still be live. Check them:"]
                     + lines)
