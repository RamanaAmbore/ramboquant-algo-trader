"""Groww fills DERIVED from the cached order book (no adapter / broker-layer change).

Groww has no day-wide trade book, and its `orders()` is paginated and throttled, so
this module adds NO broker call: it reads the route-level `orders` cache
(`peek_stale("orders")`, the same 15 s shared 15 s orders-cache snapshot
the orders_helpers order-snapshot helper and the order poll / chase / UI fill) and turns
every increase of an order's cumulative filled quantity into one `trade_fills` row:

    trade_id = "<order_id>:<cumulative_filled_qty>"     source = 'derived_from_order'
    quantity = the INCREASE since the last stored row of that order
    price    = the order's AVERAGE price (a per-fill price is not available from Groww)

These rows are therefore approximations, never broker trade ids: the route/MCP output
flags them `derived: true`. Idempotent: the same cumulative quantity maps to the same
`trade_id`; the prior cumulative quantity is the sum of that order's stored derived rows.
Capture depends on something refreshing the orders cache (UI, order poll, chase): this
module never refreshes it, so an increase seen only on a later refresh lands with
`quality='delayed'` (timestamp or cache age beyond 60 s). `filled_at` is the time the
increase was observed (an upper bound), never the order's own timestamp.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from backend.api.algo.trade_fill_context import DELAYED_AFTER_S, cache_age_s
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import mask_account

logger = get_logger(__name__)

SOURCE = "derived_from_order"
from backend.shared.helpers.cadence import ORDERS_TTL_S as _ORDERS_TTL_S  # noqa: E402


def is_groww(broker_id: str) -> bool:
    return "groww" in str(broker_id or "").lower()


def _filled_at(row: Any, captured_at: datetime, cache_age: Optional[float]) -> tuple[datetime, str]:
    """(time, quality). A per-fill time does not exist for a derived row: `filled_at` is
    the time the increase was OBSERVED (the cache frame's time, an upper bound of the
    fill), never the order's own timestamp (for a resting limit order that is the
    placement / ack time, which would misdate a later partial fill). Quality is 'live'
    only when the frame is fresh AND the order's timestamp is itself within 60 s of the
    observation (an order that filled promptly); otherwise 'delayed'."""
    from backend.api.algo.trade_fills import _aware_ist
    observed = captured_at - timedelta(seconds=max(0.0, cache_age or 0.0))
    ts = _aware_ist(getattr(row, "exchange_timestamp", None)) or _aware_ist(getattr(row, "order_timestamp", None))
    prompt = ts is not None and 0.0 <= (observed - ts).total_seconds() <= DELAYED_AFTER_S
    fresh = (cache_age or 0.0) <= DELAYED_AFTER_S
    return observed, "live" if (prompt and fresh) else "delayed"


def derive_fills(rows: list, raw_account: str, prior: dict[str, int], captured_at: datetime,
                 cache_age: Optional[float]) -> tuple[list[dict], int]:
    """(fills, unverified): one fill per order whose cumulative filled quantity exceeds
    what is already stored. `prior` is {order_id: stored cumulative quantity}."""
    from backend.api.algo.expiry_freeze import session_date_of
    out: list[dict] = []
    unverified = 0
    for r in rows:
        if getattr(r, "account", None) != raw_account:
            continue
        oid, cum = str(getattr(r, "order_id", "") or ""), int(getattr(r, "filled_quantity", 0) or 0)
        price = float(getattr(r, "average_price", 0) or 0)
        side = str(getattr(r, "transaction_type", "") or "").upper()
        if not (oid and cum > prior.get(oid, 0) and price > 0 and side in ("BUY", "SELL")):
            continue
        if getattr(r, "qty_unverified", False):
            unverified += 1              # unit unknown (MCX lots vs contracts): never store it
            continue
        ts, quality = _filled_at(r, captured_at, cache_age)
        out.append({
            "trade_id": f"{oid}:{cum}", "order_id": oid, "exchange": str(r.exchange or ""),
            "symbol": str(r.tradingsymbol), "product": str(getattr(r, "product", "") or "")[:8], "side": side,
            "quantity": cum - prior.get(oid, 0), "price": price, "filled_at": ts,
            "session_date": session_date_of(ts), "quality": quality, "broker": "groww",
        })
    return out, unverified


async def _prior_cumulative(session, masked: str, order_ids: list[str]) -> dict[str, int]:
    from sqlalchemy import func, select
    from backend.api.models_trade_fills import TradeFill
    if not order_ids:
        return {}
    rows = (await session.execute(
        select(TradeFill.order_id, func.sum(TradeFill.quantity)).where(
            TradeFill.broker == "groww", TradeFill.account_key == masked,
            TradeFill.source == SOURCE, TradeFill.order_id.in_(order_ids)).group_by(TradeFill.order_id))).all()
    return {str(o): int(q or 0) for o, q in rows}


def cached_orders() -> tuple[list, Optional[float]]:
    """(rows, cache age in s) from the route-level orders cache; ([], None) when never
    cached. Cache only: this never triggers a fetch."""
    from backend.api.cache import peek_stale
    resp = peek_stale("orders")
    return list(getattr(resp, "rows", None) or []), cache_age_s("orders", _ORDERS_TTL_S)


async def record_derived_fills(session, raw_account: str, rows: list, cache_age: Optional[float]) -> dict:
    """Derive, attribute and insert one Groww account's fills. Never raises for a bad
    row; counters {seen, new, inserted, held, skipped}."""
    from backend.api.algo.trade_fills import account_is_writable, attribute_and_store
    stats = {"seen": 0, "new": 0, "inserted": 0, "held": 0, "skipped": 0}
    mine = [r for r in rows if getattr(r, "account", None) == raw_account and int(getattr(r, "filled_quantity", 0) or 0) > 0]
    if not mine:
        return stats
    if not account_is_writable(raw_account):
        stats["skipped"] = len(mine)
        return stats
    masked = mask_account(raw_account)
    prior = await _prior_cumulative(session, masked, sorted({str(r.order_id) for r in mine}))
    fills, unverified = derive_fills(mine, raw_account, prior, datetime.now(timezone.utc), cache_age)
    stats["seen"] = stats["new"] = len(fills)
    stats["held"] = unverified
    if not fills:
        return stats
    return await attribute_and_store(session, "groww", raw_account, masked, fills, SOURCE, stats)
