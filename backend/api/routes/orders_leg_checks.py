"""Order checks shared by the ticket and the basket (#192).

The basket takes the reason as a string so one refused leg never aborts the rest.
"""
from __future__ import annotations

import asyncio

from litestar.exceptions import HTTPException

from backend.shared.exchanges import FO_EXCHANGES, is_commodity_exchange
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.order_limits import FO_FAT_FINGER_LOT_CAP, MCX_MAX_LOTS

logger = get_logger(__name__)

_FILL_READ_S = 3.0


def signed_in(value, account: str, request):
    """Preflight blocker text is built with the account masked, so logs, audit
    and MCP stay masked. Give the signed-in caller the real id back (#33)."""
    from backend.api.auth_guard import should_mask_accounts
    from backend.shared.helpers.utils import mask_account
    if not account or should_mask_accounts(request):
        return value
    masked = mask_account(account)
    if isinstance(value, str):
        return value.replace(masked, account)
    if isinstance(value, dict):
        return {k: signed_in(v, account, request) for k, v in value.items()}
    if isinstance(value, list):
        return [signed_in(v, account, request) for v in value]
    return value


def lot_cap_breached(exchange: str, lots: int, is_close: bool) -> int | None:
    """The lot cap this F&O order exceeds, else None. One rule for ticket, basket
    and modify; `is_close` must be the server-verified value, never the claim."""
    if is_close or exchange not in FO_EXCHANGES:
        return None
    cap = MCX_MAX_LOTS if is_commodity_exchange(exchange) else FO_FAT_FINGER_LOT_CAP
    return cap if lots > cap else None


def breaker_refusal(account: str, sym: str, side: str, qty: int) -> str | None:
    """Reason when this order has been rejected too often in the last hour."""
    from backend.api.routes import orders_helpers as oh
    key = oh._rejection_key(account, sym, side, qty)
    count = oh._rejection_count(key)
    if count < oh._REJECTION_THRESHOLD:
        return None
    oh._maybe_send_breaker_alert(key, account, sym, side, qty,
                                 f"{count} rejections in last hour")
    logger.warning(f"[BREAKER] BLOCKED — {key} has {count} rejections in last hour")
    # #33: signed-in response, real id; the audit copy is masked (audit.py).
    return (f"Circuit breaker: {oh._REJECTION_THRESHOLD}+ rejections "
            f"in the last hour for {sym} {side} {qty} on {account}. "
            "Further attempts blocked until the breaker resets. "
            "Check margin / segment scope, then wait or reset.")


def note_rejection(account: str, sym: str, side: str, qty: int, reason) -> None:
    """Count one rejection towards the breaker. A chase confirm timeout is not one."""
    from backend.api.routes import orders_helpers as oh
    if isinstance(reason, oh.ChaseConfirmTimeout):
        return
    key = oh._rejection_key(account, sym, side, qty)
    if oh._record_rejection(key) >= oh._REJECTION_THRESHOLD:
        oh._maybe_send_breaker_alert(key, account, sym, side, qty, str(reason)[:200])


def clear_breaker(account: str, sym: str, side: str, qty: int) -> None:
    from backend.api.routes import orders_helpers as oh
    oh._clear_rejections(oh._rejection_key(account, sym, side, qty))


def settled_legs(legs, results: list, held: list, running: dict):
    """`enumerate(legs)` that gives back a failed leg's strategy-cap reservation
    (#192). `held` is the current leg's [(strategy_id, notional)]; the caller
    empties it when the order may be live despite the error."""
    for i, leg in enumerate(legs):
        held.clear()
        yield i, leg
        if any(r.leg_index == i and r.status == "error" for r in results):
            for sid, notional in held:
                running[sid] = running.get(sid, 0.0) - notional


async def leg_refusal(leg, mode: str, account: str, exchange: str, sym: str,
                      side: str, qty: int, running: dict | None = None, *,
                      is_close: bool = False, held: list | None = None) -> str | None:
    """Breaker (live) and strategy capacity cap for one basket leg. `running`
    carries the notional already accepted per strategy across the whole request;
    `is_close` is the server-verified value, and such a leg is not capped."""
    if mode == "live":
        tripped = breaker_refusal(account, sym, side, qty)
        if tripped:
            return tripped
    if is_close or not leg.strategy_id:
        return None
    from backend.api.routes import orders_place
    try:
        reserved = await orders_place._enforce_capacity_guard(
            strategy_id=int(leg.strategy_id), account=account, tradingsymbol=sym,
            exchange=exchange, side_kite=side, quantity=qty,
            price_hint=float(leg.price) if leg.price else None, running=running)
    except HTTPException as e:
        return str(e.detail)
    except Exception as e:
        logger.warning(f"capacity check failed for {sym}: {e}")
        return "Could not check the strategy capacity cap — order NOT placed. Please retry."
    if reserved and held is not None:
        held.append((int(leg.strategy_id), reserved))
    return None


async def _modify_row(order_id: str):
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        rows = (await s.execute(select(AlgoOrder).where(
            AlgoOrder.broker_order_id == str(order_id)))).scalars().all()
    return rows[0] if rows else None


def _was_replaced(row, filled: int) -> bool:
    """True when the resting broker order was placed for the remainder only.

    A chase replaces its order with one for what is left. Old ids are recorded
    on the row; a partly filled row under a running chase is treated the same
    way, because some replace paths record nothing."""
    ids = getattr(row, "superseded_broker_order_ids_json", None)
    if isinstance(ids, str) and ids.strip() not in ("", "[]"):
        return True
    from backend.api.algo.chase import is_chase_active
    return filled > 0 and is_chase_active(getattr(row, "id", None))


def _effective_fill(row, filled: int, resting: int | None) -> int | None:
    """Contracts filled on the resting broker order. Unread: none on a row with
    no fills, all of them on a never-replaced order, else unknown (None)."""
    if resting is not None:
        return resting
    if filled == 0:
        return 0
    return None if _was_replaced(row, filled) else filled


def open_sizes(row, new_qty: int | None, resting: int | None = None) -> tuple[int, int, int]:
    """(filled, unfilled now, unfilled after a modify to `new_qty`), in contracts.

    A broker modify sets the total of the resting order, so what it leaves open
    is `new_qty` less that order's own fill; unknown counts all of `new_qty`."""
    filled = int(row.filled_quantity or 0) if hasattr(row, "filled_quantity") else 0
    now = max(0, int(row.quantity or 0) - filled)
    if new_qty is None:
        return filled, now, now
    done = _effective_fill(row, filled, resting)
    return filled, now, max(0, int(new_qty) - (done or 0))


def row_total_after(row, new_qty: int, resting: int | None) -> int | None:
    """The row's total (filled included) after a modify; None: leave it alone."""
    filled = int(row.filled_quantity or 0)
    done = _effective_fill(row, filled, resting)
    if done is None or int(new_qty) <= done:
        return None
    return max(0, filled - done) + int(new_qty)


def to_contracts(exchange: str, symbol: str, account: str, raw) -> int | None:
    """A broker order quantity in contracts; None while the MCX lot is unknown."""
    from backend.api.algo import chase
    raw = int(raw or 0)
    if raw > 0 and is_commodity_exchange(exchange):
        if chase._lot_size_sync(exchange, symbol) <= 0:
            return None
        return chase._ch_reverse_translate_mcx_filled(
            chase.ChaseConfig(exchange=exchange), symbol, account, raw)
    return raw


async def resting_fill(row, order_id: str) -> int | None:
    """The broker's fill on this one order in contracts, or None when unread.
    Read only for a row that has fills or was replaced."""
    filled = int(getattr(row, "filled_quantity", 0) or 0)
    if not (filled or _was_replaced(row, filled)):
        return None
    from backend.api.algo import chase
    from backend.brokers.priority import order_to_thread
    try:
        snap = await asyncio.wait_for(
            order_to_thread(chase._order_status, row.account, str(order_id)), _FILL_READ_S)
        if not snap.get("status"):
            return None
        return to_contracts(row.exchange, row.symbol, row.account, int(snap["filled_quantity"]))
    except Exception as e:
        logger.warning(f"fill read for order {order_id} failed: {e}")
        return None


async def _read_net(row) -> float | None:
    """Signed held contracts for the row's position: None when the positions
    could not be read, 0.0 when they were read and hold no such row."""
    from backend.api.algo.account_positions import fetch_account_positions
    from backend.brokers.priority import order_to_thread
    try:
        dfs = await order_to_thread(
            fetch_account_positions, account=row.account, force_refresh=True)
        if not dfs or any(df.attrs.get(k) for df in dfs
                          for k in ("stale", "fetch_failed", "interval_skipped")):
            return None
        return float(sum(_matching_qty(df, row) for df in dfs))
    except Exception as e:
        logger.warning(f"close check could not read positions for {row.symbol}: {e}")
        return None


def _matching_qty(df, row) -> float:
    if df.empty:
        return 0.0
    mask = df["tradingsymbol"].astype(str).str.upper() == str(row.symbol).upper()
    for col, want in (("account", row.account), ("exchange", row.exchange),
                      ("product", row.product)):
        if want and col in df.columns:
            mask &= df[col].astype(str).str.upper() == str(want).upper()
    return float(df.loc[mask, "quantity"].astype(float).sum())


async def _modify_capacity(row, side: str, unfilled: int, price) -> str | None:
    if not row.strategy_id:
        return None
    from backend.api.routes import orders_place
    try:
        await orders_place._enforce_capacity_guard(
            strategy_id=int(row.strategy_id), account=row.account,
            tradingsymbol=row.symbol, exchange=row.exchange, side_kite=side,
            quantity=unfilled, price_hint=price)
    except HTTPException as e:
        return str(e.detail)
    except Exception as e:
        logger.warning(f"capacity check on modify failed for {row.symbol}: {e}")
        return "Could not check the strategy capacity cap — order not modified. Please retry."
    return None


async def _fo_growth_verdict(row, side: str, filled: int, unfilled: int) -> tuple[bool, str | None]:
    """(exempt from the caps, refusal) for an F&O order whose open size rises."""
    from backend.brokers.adapters.kite import get_lot_size
    lot = int(await get_lot_size(row.exchange, row.symbol) or 0)
    if lot <= 0:
        return False, f"Lot size for {row.symbol} is unavailable — order not modified."
    if (row.intent or "").lower() == "close":
        net = await _read_net(row)
        if net is not None:
            if unfilled <= (-net if side == "BUY" else net):
                return True, None
            return False, (f"{row.symbol}: the position is now {int(net)}, so {side} "
                           f"{unfilled} more is not a close. Order not modified.")
    lots = (filled + unfilled) // lot
    cap = lot_cap_breached(row.exchange, lots, False)
    if cap:
        return False, (f"{lots} lots exceeds the {cap}-lot safety cap "
                       f"(lot_size={lot}). Order not modified.")
    return False, None


async def modify_refusal(order_id: str, new_qty: int | None, price=None) -> str | None:
    """Reason to refuse a modify that raises a live order's size or price (#192).

    `new_qty` (None on a price-only modify) and the row are in contracts. The
    lot caps apply when the unfilled size rises; a close is exempt only when the
    position read now still backs all of it. The strategy cap counts the order's
    own unfilled quantity whenever its notional rises."""
    try:
        row = await _modify_row(order_id)
    except Exception as e:
        logger.warning(f"size check could not read order {order_id}: {e}")
        if new_qty is None:  # never block a re-price on a database fault
            return None
        return "Could not check the size cap — order not modified. Please retry."
    if row is None or (row.mode or "").lower() != "live":
        return None
    resting = None if new_qty is None else await resting_fill(row, order_id)
    return await _row_modify_refusal(row, new_qty, price, resting)


async def _row_modify_refusal(row, new_qty: int | None, price, resting) -> str | None:
    filled, now, after = open_sizes(row, new_qty, resting)
    old_px = float(getattr(row, "current_limit", None) or row.initial_price or 0)
    new_px = float(price or 0) or old_px
    grows = after > now
    if not (grows or after * new_px > now * old_px):
        return None
    side = (row.transaction_type or "").upper()
    if row.exchange in FO_EXCHANGES:
        if grows:
            exempt, why = await _fo_growth_verdict(row, side, filled, after)
            if exempt or why:
                return why
        elif (row.intent or "").lower() == "close":
            return None
    return await _modify_capacity(row, side, after, new_px or None)
