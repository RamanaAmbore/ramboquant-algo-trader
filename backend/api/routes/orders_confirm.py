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

logger = get_logger(__name__)

_REUSE_QUOTE_S = 3.0   # oldest quote the spread gate accepts; not a setting on purpose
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
    head = f"Repeat order: {side} {symbol}, account {account}"
    try:
        prev = await _previous_order()
    except Exception as e:
        logger.warning(f"[CONFIRM] repeat check failed: {e}")
        return f"{head}: earlier orders could not be checked."
    if (prev is None or prev.status in _DID_NOTHING
            or (prev.account, prev.symbol, prev.transaction_type) != (account, symbol, side)):
        return None
    return f"{head} is the same as the order placed just before (qty {prev.quantity})."


async def _recent_quote(keys: list[str]) -> dict:
    from backend.api.helpers.quote_gateway import order_quote
    from backend.brokers.registry import get_market_data_broker
    return await order_quote(get_market_data_broker(), keys, _REUSE_QUOTE_S, "spread-gate",
                             two_sided=True)


async def _prefetch_spread_quotes(legs) -> None:
    """One quote call for all the option legs of a basket instead of one each.
    Best effort: each leg still checks for itself and fails closed."""
    keys = sorted({f"{(x or '').upper()}:{(s or '').strip().upper()}"
                   for _a, s, x, _side, intent in legs
                   if _opens_option((s or "").strip().upper(), (x or "").upper(), intent)})
    if len(keys) < 2:
        return
    try:
        await _recent_quote(keys)
    except Exception as e:
        logger.warning(f"[CONFIRM] spread quote prefetch failed: {e}")


async def spread_warning(symbol: str, exchange: str, max_pct: float | None = None) -> str | None:
    from backend.api.algo.spread_check import check_spreads, resolve_max_spread_pct
    threshold, _ = resolve_max_spread_pct(None, {"wing_max_spread_pct": max_pct})
    result = (await check_spreads([{"tradingsymbol": symbol, "exchange": exchange}], threshold,
                                  quote_fn=_recent_quote))[0]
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
    if not confirm_spread:
        await _prefetch_spread_quotes(legs)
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


async def confirm_basket(data, eff_mode: str, unbacked: set = frozenset()) -> None:
    """`unbacked`: (group, leg) indexes whose close claim the position does not show."""
    if eff_mode == "live":
        await require_confirmation(
            [((g.account or "").strip(), leg.tradingsymbol, leg.exchange, leg.transaction_type,
              None if (n, i) in unbacked else leg.intent)
             for n, g in enumerate(data.groups) for i, leg in enumerate(g.legs)],
            max_spread_pct=getattr(data, "max_spread_pct", None),
            confirm_repeat=getattr(data, "confirm_repeat", False),
            confirm_spread=getattr(data, "confirm_spread", False))
