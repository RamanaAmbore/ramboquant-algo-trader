"""Fat-finger confirmation for orders a person places.

Refuses (409 `needs_confirmation`) a live manual order that repeats the manual
order placed just before it (same account, symbol and side), or an opening option order whose bid/ask spread is too wide,
until the request carries the matching confirm flag. Agent and chase orders do
not come through these routes.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from litestar.exceptions import HTTPException

from backend.shared.exchanges import FO_EXCHANGES
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import mask_account

logger = get_logger(__name__)

_NOT_AT_BROKER = ("HELD", "DRAFT")
_DID_NOTHING = ("REJECTED", "CANCELLED", "UNFILLED")   # placing it again is no duplicate


async def _previous_order():
    """The live order a person placed last today (IST), whatever it was for.
    Positions, agent orders and older orders are never compared."""
    from sqlalchemy import or_, select
    from backend.api.algo.agent_engine import get_agent_id_by_slug
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    manual = await get_agent_id_by_slug("manual")
    today = datetime.now(ZoneInfo("Asia/Kolkata")).replace(hour=0, minute=0, second=0, microsecond=0)
    async with async_session() as s:
        return (await s.execute(select(AlgoOrder).where(
            AlgoOrder.mode == "live", AlgoOrder.engine == "live",
            AlgoOrder.status.not_in(_NOT_AT_BROKER), AlgoOrder.created_at >= today,
            or_(AlgoOrder.agent_id.is_(None), AlgoOrder.agent_id == manual),
        ).order_by(AlgoOrder.id.desc()).limit(1))).scalars().first()


async def repeat_warning(account: str, symbol: str, side: str) -> str | None:
    head = f"Repeat order: {side} {symbol}, account {mask_account(account)}"
    try:
        prev = await _previous_order()
    except Exception as e:
        logger.warning(f"[CONFIRM] repeat check failed: {e}")
        return f"{head}: earlier orders could not be checked."
    if (prev is None or prev.status in _DID_NOTHING
            or (prev.account, prev.symbol, prev.transaction_type) != (account, symbol, side)):
        return None
    return f"{head} is the same as the order placed just before (qty {prev.quantity})."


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
