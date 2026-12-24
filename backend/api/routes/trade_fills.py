"""GET /api/admin/history/trade-fills — read-only view of the per-fill `trade_fills` log.

Reader only (never writes). Gated by `cap_guard("view_audit")` like the sibling
history routes. Accounts are returned REAL (`account_key` is stored masked and unmasked on read, signed-in route);
the `account` filter accepts a raw account code (mapped to its mask) or an
already-masked key. `limit` is hard-capped at `MAX_LIMIT`.
See docs/reference/broker-conn.md ("Per-fill trade log").
"""
from __future__ import annotations

from datetime import date as _date, timedelta
from typing import Optional

import msgspec
from litestar import Controller, get
from sqlalchemy import and_, desc, select

from backend.api.database import async_session
from backend.api.models_trade_fills import TradeFill
from backend.api.rbac import cap_guard
from backend.shared.helpers.utils import is_account_registered, mask_account, unmask_account

MAX_LIMIT = 1000
DEFAULT_LIMIT = 200
_DEFAULT_DAYS = 7


class TradeFillRow(msgspec.Struct):
    broker: str
    account: str            # real id (stored masked, unmasked on read; operator rule 2026-12-24)
    trade_id: str
    order_id: str
    exchange: str
    symbol: str
    product: str
    side: str
    quantity: int
    price: float
    filled_at: str
    session_date: str
    origin: str
    algo_order_id: Optional[int]
    source: str
    quality: str
    # True for a row DERIVED from a cumulative-filled-quantity increase of an order
    # (Groww; source='derived_from_order'): `price` is the order's average price, not a
    # per-fill price, and `trade_id` is "<order_id>:<cumulative qty>", not a broker trade id.
    derived: bool = False
    # Cached-only market snapshot (algo/trade_fill_context.py); only with include_context=true.
    context: Optional[dict] = None


class TradeFillsResponse(msgspec.Struct):
    rows: list[TradeFillRow]
    count: int
    limit: int
    from_date: str
    to_date: str
    # Counts-only summary of the last Console-tradebook reconcile (see
    # algo/trade_fill_reconcile.py): {from,to,console,present,inserted,skipped_accounts,ran_at}.
    # `inserted` > 0 means the poll had a gap that reconcile filled.
    reconcile: Optional[dict] = None


def _last_reconcile() -> Optional[dict]:
    import json
    from backend.api.algo.trade_fill_reconcile import LAST_SUMMARY_KEY
    from backend.shared.helpers.settings import get_string
    try:
        raw = get_string(LAST_SUMMARY_KEY, "")
        return json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None


def _day(s: Optional[str]) -> Optional[_date]:
    try:
        return _date.fromisoformat(str(s).strip()[:10]) if s else None
    except ValueError:
        return None


def account_key_filter(account: str) -> str:
    """Raw registered account -> its mask; anything else is taken as an already-masked key."""
    a = account.strip()
    return mask_account(a) if is_account_registered(a) else a


def build_conditions(df: _date, dt: _date, symbol: Optional[str], account: Optional[str], origin: Optional[str]) -> list:
    conds: list = [TradeFill.session_date >= df, TradeFill.session_date <= dt]
    if symbol:
        conds.append(TradeFill.symbol == symbol.strip().upper())
    if account:
        conds.append(TradeFill.account_key == account_key_filter(account))
    if origin:
        o = origin.strip()
        conds.append(TradeFill.origin.like("agent:%") if o == "agent" else TradeFill.origin == o)
    return conds


def to_row(r: TradeFill, include_context: bool = False) -> TradeFillRow:
    return TradeFillRow(
        broker=r.broker, account=unmask_account(r.account_key), trade_id=r.trade_id, order_id=r.order_id,
        exchange=r.exchange, symbol=r.symbol, product=r.product, side=r.side,
        quantity=int(r.quantity), price=float(r.price), filled_at=r.filled_at.isoformat(),
        session_date=r.session_date.isoformat(), origin=r.origin, algo_order_id=r.algo_order_id,
        source=r.source, quality=r.quality, derived=r.source == "derived_from_order",
        context=(r.context if include_context else None),
    )


async def query_trade_fills(
    from_date: Optional[str], to_date: Optional[str], symbol: Optional[str],
    account: Optional[str], origin: Optional[str], limit: int, include_context: bool = False,
) -> TradeFillsResponse:
    df, dt = _day(from_date), _day(to_date)
    if dt is None:
        from datetime import datetime, timezone
        from backend.api.algo.expiry_freeze import session_date_of
        dt = session_date_of(datetime.now(timezone.utc))
    if df is None:
        df = dt - timedelta(days=_DEFAULT_DAYS)
    limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    async with async_session() as s:
        rows = (await s.execute(
            select(TradeFill).where(and_(*build_conditions(df, dt, symbol, account, origin)))
            .order_by(desc(TradeFill.filled_at), desc(TradeFill.id)).limit(limit)
        )).scalars().all()
    return TradeFillsResponse(
        rows=[to_row(r, include_context) for r in rows], count=len(rows), limit=limit,
        from_date=df.isoformat(), to_date=dt.isoformat(), reconcile=_last_reconcile(),
    )


class TradeFillsController(Controller):
    path = "/api/admin/history"

    @get("/trade-fills", guards=[cap_guard("view_audit")])
    async def list_trade_fills(
        self,
        from_date: Optional[str] = None,
        to_date:   Optional[str] = None,
        symbol:    Optional[str] = None,
        account:   Optional[str] = None,
        origin:    Optional[str] = None,    # exact, or 'agent' for every agent:<name>
        limit:     int = DEFAULT_LIMIT,
        include_context: bool = False,
    ) -> TradeFillsResponse:
        """Per-fill log, newest first, over a session-date window (default last 7 days)."""
        return await query_trade_fills(from_date, to_date, symbol, account, origin, limit, include_context)
