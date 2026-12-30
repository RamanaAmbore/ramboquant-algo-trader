"""#187: date-range P&L totals (period-end total_pnl, summed day_pnl)."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import create_engine, text

from backend.api.routes import admin
from backend.api.routes.admin_pnl_helpers import _pnl_build_where


class _Session:
    """Runs the real SQL on sqlite behind the async `execute` the routes use."""

    def __init__(self):
        self.conn = create_engine("sqlite://").connect()
        self.conn.execute(text(
            "CREATE TABLE daily_book (date TEXT, account TEXT, segment TEXT, kind TEXT, "
            "symbol TEXT, qty REAL, avg_cost REAL, total_pnl REAL, day_pnl REAL)"))

    def add(self, day, kind, symbol, total, day_pnl, account="A", segment="equity"):
        self.conn.execute(text(
            "INSERT INTO daily_book VALUES (:d,:a,:s,:k,:y,10,100,:t,:p)"),
            dict(d=day, a=account, s=segment, k=kind, y=symbol, t=total, p=day_pnl))

    async def execute(self, stmt, params=None):
        return self.conn.execute(stmt, params or {})


@pytest.mark.asyncio
async def test_range_total_pnl_is_period_end_and_day_pnl_sums():
    s = _Session()
    s.add("2026-12-28", "holdings", "H", 1000, 100)
    s.add("2026-12-29", "holdings", "H", 1200, 200)
    s.add("2026-12-28", "positions", "P", 500, 500)
    s.add("2026-12-29", "positions_empty", "__EMPTY__", None, None, segment="none")   # flat
    s.add("2026-12-29", "funds", "__seg__", 900000, 7000)
    params = {"d_from": date(2026, 12, 28), "d_to": date(2026, 12, 29)}
    _, where = _pnl_build_where("all", "all")

    summ = await admin._pnl_fetch_summary(s, where, params)
    assert (summ["total_pnl"], summ["day_pnl"]) == (1200, 800)
    seg, acct, sym = await admin._pnl_fetch_aggregates(s, where, params)
    assert [(r["segment"], r["total_pnl"], r["day_pnl"]) for r in seg] == [("equity", 1200, 800)]
    assert {r["kind"]: r["total_pnl"] for r in acct} == {"holdings": 1200, "positions": 0}
    assert {r["symbol"]: r["total_pnl"] for r in sym} == {"H": 1200, "P": 0}
    series, _ = await admin._pnl_fetch_daily_series(s, where, "all", "all", params)
    assert [(r["total_pnl"], r["day_pnl"]) for r in series] == [(1500, 600), (1200, 200)]
