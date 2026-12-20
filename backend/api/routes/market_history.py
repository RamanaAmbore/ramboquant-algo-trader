"""GET /api/admin/history/market-history — read-only dated Market summary/outlook history.

Reader only. `cap_guard("view_audit")` like the sibling history routes. Newest first.
"""
from __future__ import annotations

from typing import Optional

import msgspec
from litestar import Controller, get
from litestar.exceptions import HTTPException
from sqlalchemy import desc, select

from backend.api.database import async_session
from backend.api.helpers.market_history import KINDS, _model_for
from backend.api.rbac import cap_guard

MAX_LIMIT = 400
DEFAULT_LIMIT = 30


class MarketHistoryRow(msgspec.Struct):
    cycle_date: str
    content: str
    generated_by: str
    model: Optional[str]
    status: str
    input_hash: Optional[str]
    created_at: str


class MarketHistoryResponse(msgspec.Struct):
    kind: str
    rows: list[MarketHistoryRow]
    count: int
    limit: int


async def query_market_history(kind: str, limit: int = DEFAULT_LIMIT) -> MarketHistoryResponse:
    if kind not in KINDS:
        raise HTTPException(status_code=400, detail="kind must be report or outlook")
    limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    M = _model_for(kind)
    async with async_session() as s:
        rows = (await s.execute(select(M).order_by(desc(M.cycle_date)).limit(limit))).scalars().all()
    return MarketHistoryResponse(kind=kind, count=len(rows), limit=limit, rows=[
        MarketHistoryRow(cycle_date=r.cycle_date.isoformat(), content=r.content, generated_by=r.generated_by,
                         model=r.model, status=r.status, input_hash=r.input_hash,
                         created_at=r.created_at.isoformat()) for r in rows])


class MarketHistoryController(Controller):
    path = "/api/admin/history"

    @get("/market-history", guards=[cap_guard("view_audit")])
    async def list_market_history(self, kind: str = "report", limit: int = DEFAULT_LIMIT) -> MarketHistoryResponse:
        """Append-only dated history, newest first. kind=report|outlook."""
        return await query_market_history(kind, limit)
