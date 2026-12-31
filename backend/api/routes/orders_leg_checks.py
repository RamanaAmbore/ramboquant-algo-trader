"""Order checks shared by the ticket and the basket (#192).

The basket takes the reason as a string so one refused leg never aborts the rest.
"""
from __future__ import annotations

from litestar.exceptions import HTTPException

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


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


async def leg_refusal(leg, mode: str, account: str, exchange: str, sym: str,
                      side: str, qty: int) -> str | None:
    """Breaker (live) and strategy capacity cap for one basket leg."""
    if mode == "live":
        tripped = breaker_refusal(account, sym, side, qty)
        if tripped:
            return tripped
    if not leg.strategy_id:
        return None
    from backend.api.routes import orders_place
    try:
        await orders_place._enforce_capacity_guard(
            strategy_id=int(leg.strategy_id), account=account, tradingsymbol=sym,
            exchange=exchange, side_kite=side, quantity=qty,
            price_hint=float(leg.price) if leg.price else None)
    except HTTPException as e:
        return str(e.detail)
    except Exception as e:
        logger.warning(f"capacity check failed for {sym}: {e}")
        return "Could not check the strategy capacity cap — order NOT placed. Please retry."
    return None
