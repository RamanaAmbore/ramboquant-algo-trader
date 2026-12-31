"""Guards around the order a screen sends and the fill events it receives.

A screen still listing a filled leg can send its close again; unchecked, that
is placed as a new position.
"""

from __future__ import annotations

from collections import deque
from types import SimpleNamespace

from litestar.exceptions import HTTPException

from backend.shared.exchanges import FO_EXCHANGES, exch_or_default
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_FILL_REPORTED: deque = deque(maxlen=500)


def announce_fill(row) -> None:
    """Tell caches and screens about a filled row, as a postback would.

    Without it a fill that sends no postback left the positions cache, the
    close plan and the open pages showing the pre-fill position."""
    if (getattr(row, "mode", None) or "") != "live":
        return                       # paper fills announce themselves
    try:
        from backend.api.routes.orders import _postback_broadcast_fanout
        from backend.shared.helpers.utils import mask_account
        _postback_broadcast_fanout(
            status="COMPLETE", order_id=row.broker_order_id, account=row.account,
            masked=mask_account(row.account), symbol=row.symbol, txn=row.transaction_type,
            qty=row.filled_quantity or row.quantity, price=row.fill_price,
            broker="chase",          # row quantities are already in contracts
            exchange=row.exchange)
    except Exception as e:
        logger.warning(f"fill announce failed for row {getattr(row, 'id', '?')}: {e}")


def first_fill_report(order_id) -> bool:
    """False when this order's fill was already broadcast: it arrives from the
    chase and from the broker postback, and screens add each event."""
    if not order_id:
        return True
    if str(order_id) in _FILL_REPORTED:
        return False
    _FILL_REPORTED.append(str(order_id))
    return True


async def refuse_stale_close(data, account: str, sym: str, side: str, contracts: int) -> None:
    """Refuse a live order sent as a CLOSE that the position no longer backs.

    It used to fall back to the size cap and be placed, opening the opposite
    position. Only a position that was actually read is refused: an unreadable
    or absent row keeps the old handling (cap, no bypass). F&O only: a part-sold
    holding shows as a negative cash row while the rest is still sellable."""
    if data.exchange not in FO_EXCHANGES:
        return
    if (data.mode or "").lower() != "live" or (data.intent or "").lower() != "close":
        return
    from backend.api.routes import orders_place
    net = await orders_place._fetch_net_position_qty(
        sym, data.exchange, account, product=data.product, force_refresh=True)
    if net is None:
        return
    closable = -net if side == "BUY" else net
    if contracts <= closable:
        return
    raise HTTPException(status_code=409, detail=(
        f"{sym}: the position is now {int(net)}, so {side} {contracts} is not a close "
        f"(it would open {contracts - int(max(closable, 0))} the other way). "
        "Nothing was placed. Refresh and check the position."))


async def stale_leg_close(leg, mode: str, exchange: str, account: str, sym: str,
                          side: str, contracts: int) -> str | None:
    """`refuse_stale_close` for one basket leg: the reason, not a raise, so the
    legs already placed in the same group keep their results."""
    try:
        await refuse_stale_close(SimpleNamespace(
            exchange=exchange, mode=mode, intent=getattr(leg, "intent", None),
            product=leg.product or "NRML"), account, sym, side, contracts)
    except HTTPException as e:
        return e.detail
    return None


async def overclosing_legs(data, mode: str) -> dict[tuple[int, int], str]:
    """Close legs for one position in one basket, checked together (#192).

    The net is read once, before anything is placed, and allotted in leg order;
    keys are (group index, leg index). An unreadable position is left to the
    per-leg checks, as on the ticket."""
    if mode != "live":
        return {}
    same: dict[tuple, list] = {}
    for g, grp in enumerate(data.groups):
        for i, leg in enumerate(grp.legs):
            exch = exch_or_default(leg.exchange).upper()
            if exch in FO_EXCHANGES and (leg.intent or "").lower() == "close":
                key = ((grp.account or "").strip(), exch, leg.tradingsymbol.upper().strip(),
                       leg.product or "NRML", leg.transaction_type.upper())
                same.setdefault(key, []).append((g, i, int(leg.quantity or 0)))
    refused: dict[tuple[int, int], str] = {}
    for (account, exch, sym, product, side), legs in same.items():
        if len(legs) < 2:
            continue
        from backend.api.routes import orders_place
        from backend.brokers.adapters.kite import get_lot_size
        net = await orders_place._fetch_net_position_qty(
            sym, exch, account, product=product, force_refresh=True)
        if net is None:
            continue
        try:
            lot = int(await get_lot_size(exch, sym) or 0)
        except Exception:
            lot = 0
        left = max(0, -net if side == "BUY" else net)
        for g, i, lots in legs:
            want = max(0, lots) * lot
            if want > left or (lot <= 0 and (g, i) != legs[0][:2]):
                refused[(g, i)] = (
                    f"{sym}: the close legs in this basket add up to more than the "
                    f"position ({int(net)}). This leg was not placed.")
            else:
                left -= want
    return refused


async def unbacked_closes(data, mode: str) -> set[tuple[int, int]]:
    """Option legs claiming a close the position does not show (#192).

    The ticket verifies first and then asks for the spread confirmation, so
    these are confirmed as opening orders; keys are (group index, leg index)."""
    found: set[tuple[int, int]] = set()
    if mode != "live" or getattr(data, "confirm_spread", False):
        return found
    from backend.api.routes import orders_place
    from backend.brokers.adapters.kite import get_lot_size
    for g, grp in enumerate(data.groups):
        for i, leg in enumerate(grp.legs):
            exch = exch_or_default(leg.exchange).upper()
            sym = leg.tradingsymbol.upper().strip()
            if (exch not in FO_EXCHANGES or not sym.endswith(("CE", "PE"))
                    or (leg.intent or "").lower() != "close"):
                continue
            try:
                contracts = int(leg.quantity or 0) * int(await get_lot_size(exch, sym) or 0)
                backed = contracts > 0 and await orders_place._verify_close_intent(
                    sym=sym, exchange=exch, side=leg.transaction_type.upper(),
                    account=(grp.account or "").strip(), contracts=contracts,
                    product=leg.product or None)
            except Exception as e:
                logger.warning(f"close check before confirmation failed for {sym}: {e}")
                backed = False
            if not backed:
                found.add((g, i))
    return found
