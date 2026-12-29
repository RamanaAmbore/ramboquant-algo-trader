"""Fat-finger confirmation for orders a person places.

Refuses (409 `needs_confirmation`) a live manual order that repeats a recent or
still-open one, or an opening option order whose bid/ask spread is too wide,
until the request carries the matching confirm flag. Agent and chase orders do
not come through these routes.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from litestar.exceptions import HTTPException

from backend.shared.exchanges import FO_EXCHANGES
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import mask_account

logger = get_logger(__name__)

REPEAT_WINDOW = timedelta(minutes=2)          # after a fill
_NOT_AT_BROKER = ("HELD", "DRAFT")


async def _matching_orders(account: str, symbol: str, side: str) -> list:
    """Live orders of the same account, symbol and side: still open, or filled
    within REPEAT_WINDOW."""
    from sqlalchemy import and_, or_, select
    from backend.api.database import async_session
    from backend.api.models import ALGO_ORDER_FINAL_STATUSES, AlgoOrder
    closed = tuple(ALGO_ORDER_FINAL_STATUSES) + _NOT_AT_BROKER
    since = datetime.now(timezone.utc) - REPEAT_WINDOW
    async with async_session() as s:
        return list((await s.execute(select(AlgoOrder).where(
            AlgoOrder.account == account, AlgoOrder.symbol == symbol,
            AlgoOrder.transaction_type == side, AlgoOrder.mode == "live",
            or_(AlgoOrder.status.not_in(closed),
                and_(AlgoOrder.status == "FILLED", AlgoOrder.filled_at >= since)),
        ).order_by(AlgoOrder.id.desc()).limit(5))).scalars().all())


async def repeat_warning(account: str, symbol: str, side: str) -> str | None:
    head = f"Repeat order: {side} {symbol}, account {mask_account(account)}"
    try:
        rows = await _matching_orders(account, symbol, side)
    except Exception as e:
        logger.warning(f"[CONFIRM] repeat check failed: {e}")
        return f"{head}: earlier orders could not be checked."
    if not rows:
        return None
    seen = ", ".join(f"qty {r.quantity} {'filled just now' if r.status == 'FILLED' else 'still open'}"
                     for r in rows)
    return f"{head} already has {seen}."


async def spread_warning(symbol: str, exchange: str, max_pct: float | None = None) -> str | None:
    from backend.api.algo.spread_check import check_spreads, resolve_max_spread_pct
    threshold, _ = resolve_max_spread_pct(None, {"wing_max_spread_pct": max_pct})
    result = (await check_spreads([{"tradingsymbol": symbol, "exchange": exchange}], threshold))[0]
    return None if result.ok else f"Spread: {symbol}: {result.reason}."


def _opens_option(symbol: str, exchange: str, intent: str | None) -> bool:
    """Closing orders are never held back for spread (same rule as the chain gate)."""
    return (exchange in FO_EXCHANGES and symbol.endswith(("CE", "PE"))
            and (intent or "").lower() != "close")


async def require_confirmation(legs, *, confirm_repeat: bool, confirm_spread: bool,
                               max_spread_pct: float | None = None) -> None:
    """`legs`: (account, symbol, exchange, side, intent). One refusal lists
    every warning not yet confirmed; nothing has been placed."""
    lines: list[str] = []
    needs: list[str] = []
    for account, symbol, exchange, side, intent in legs:
        symbol, side = (symbol or "").strip().upper(), (side or "").strip().upper()
        found = []
        if not confirm_repeat:
            found.append(("repeat", await repeat_warning(account, symbol, side)))
        if not confirm_spread and _opens_option(symbol, (exchange or "").upper(), intent):
            found.append(("spread", await spread_warning(symbol, exchange.upper(), max_spread_pct)))
        for kind, line in found:
            if line:
                lines.append(line)
                if kind not in needs:
                    needs.append(kind)
    if lines:
        raise HTTPException(status_code=409, detail="Confirm before placing. " + " ".join(lines),
                            extra={"needs_confirmation": needs, "lines": lines})


async def confirm_ticket(data, account: str, symbol: str, side: str) -> None:
    if (data.mode or "").lower() == "live":
        await require_confirmation(
            [(account, symbol, data.exchange, side, data.intent)],
            confirm_repeat=getattr(data, "confirm_repeat", False),
            confirm_spread=getattr(data, "confirm_spread", False))


async def confirm_basket(data, eff_mode: str) -> None:
    if eff_mode == "live":
        await require_confirmation(
            [((g.account or "").strip(), leg.tradingsymbol, leg.exchange, leg.transaction_type, leg.intent)
             for g in data.groups for leg in g.legs],
            max_spread_pct=getattr(data, "max_spread_pct", None),
            confirm_repeat=getattr(data, "confirm_repeat", False),
            confirm_spread=getattr(data, "confirm_spread", False))
