"""Read surface for `trade_fills`: GET /api/admin/history/trade-fills and the MCP tool get_trade_fills."""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
import pytest_asyncio
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

pytestmark = [pytest.mark.asyncio, pytest.mark.filterwarnings("ignore::pytest.PytestWarning")]


@compiles(JSONB, "sqlite")
def _jsonb_sqlite(t, c, **k):
    return "JSON"


@compiles(ARRAY, "sqlite")
def _array_sqlite(t, c, **k):
    return "JSON"


def _fill(trade_id, *, account="ZG####", symbol="GOLDM26DECFUT", origin="broker-direct", day=date(2026, 12, 18), hh=10):
    return dict(broker="kite", account_key=account, trade_id=trade_id, order_id="O" + trade_id, exchange="MCX",
                symbol=symbol, product="NRML", side="BUY", quantity=100, price=75000.5,
                filled_at=datetime(day.year, day.month, day.day, hh, tzinfo=timezone.utc), session_date=day,
                origin=origin, source="poll", quality="live", captured_at=datetime.now(timezone.utc))


@pytest_asyncio.fixture
async def seeded(monkeypatch):
    import backend.api.models_trade_fills as m
    import backend.api.routes.trade_fills as route
    from backend.api.database import Base
    from backend.shared.helpers.utils import register_accounts
    register_accounts(["ZG0790", "ZJ6294"])
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as c:
        await c.run_sync(lambda sc: Base.metadata.create_all(sc, tables=[m.TradeFill.__table__]))
    fac = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    async with fac() as s:
        s.add_all([m.TradeFill(**r) for r in (
            _fill("1", origin="agent:expiry-close"), _fill("2", origin="manual-platform", hh=11),
            _fill("3", account="ZJ####", symbol="NIFTY26DEC25000CE", origin="agent:loss-guard", hh=12),
            _fill("4", day=date(2026, 12, 10)),
        )])
        await s.commit()
    monkeypatch.setattr(route, "async_session", fac)
    yield route
    await eng.dispose()


async def test_window_filters_and_newest_first(seeded):
    r = await seeded.query_trade_fills("2026-12-17", "2026-12-19", None, None, None, 100)
    assert [x.trade_id for x in r.rows] == ["3", "2", "1"] and r.count == 3


async def test_symbol_account_origin_filters(seeded):
    q = lambda **k: seeded.query_trade_fills("2026-12-01", "2026-12-31", k.get("symbol"), k.get("account"), k.get("origin"), 100)  # noqa: E731
    assert [x.trade_id for x in (await q(symbol="nifty26dec25000ce")).rows] == ["3"]
    assert {x.trade_id for x in (await q(account="ZG0790")).rows} == {"1", "2", "4"}   # raw code -> mask
    assert {x.trade_id for x in (await q(account="ZJ####")).rows} == {"3"}              # masked key as-is
    assert {x.trade_id for x in (await q(origin="agent")).rows} == {"1", "3"}
    assert {x.trade_id for x in (await q(origin="agent:loss-guard")).rows} == {"3"}
    assert {x.trade_id for x in (await q(origin="broker-direct")).rows} == {"4"}


async def test_output_is_real_account_and_limit_is_hard_capped(seeded):
    r = await seeded.query_trade_fills("2026-12-01", "2026-12-31", None, None, None, 10**9)
    assert r.limit == seeded.MAX_LIMIT
    # issue #33: stored masked, returned REAL on this signed-in route
    assert {x.account for x in r.rows} == {"ZG0790", "ZJ6294"}
    assert not any("####" in x.account for x in r.rows)
    assert (await seeded.query_trade_fills("2026-12-01", "2026-12-31", None, None, None, 2)).count == 2


async def test_default_window_uses_session_date(seeded):
    r = await seeded.query_trade_fills(None, None, None, None, None, 5)
    assert date.fromisoformat(r.to_date) - date.fromisoformat(r.from_date) == __import__("datetime").timedelta(days=7)


def test_route_is_view_audit_guarded_and_registered():
    from backend.api.routes.trade_fills import TradeFillsController
    h = TradeFillsController.list_trade_fills
    assert h.guards[0].__name__ == "cap_guard__view_audit"
    assert TradeFillsController.path == "/api/admin/history"
    import backend.api.app as appmod
    assert TradeFillsController in appmod._route_handlers


def test_route_module_is_read_only():
    import inspect
    import backend.api.routes.trade_fills as route
    src = inspect.getsource(route)
    assert not any(w in src for w in ("session.add", ".add(", "commit(", "insert(", "delete(", "update("))


# ── MCP ─────────────────────────────────────────────────────────────────

class _App:
    def __init__(self):
        self.tools = {}

    def tool(self):
        def deco(fn):
            self.tools[fn.__name__] = fn
            return fn
        return deco


async def test_mcp_tool_params_cap_and_empty_fallback():
    from backend.mcp.trade_fill_tools import register
    calls = []

    async def fake_get(path, params=None):
        calls.append((path, params))
        return None

    app = _App()
    register(app, fake_get)
    out = await app.tools["get_trade_fills"](from_date="2026-12-01", symbol="X", origin="agent", limit=10**6)
    assert calls[0][0] == "/api/admin/history/trade-fills"
    assert calls[0][1] == {"limit": 500, "from_date": "2026-12-01", "symbol": "X", "origin": "agent"}
    assert out["rows"] == [] and out["count"] == 0


async def test_mcp_tool_returns_upstream_unwrapped_and_is_wired_on_the_real_server():
    from backend.mcp.trade_fill_tools import register
    payload = {"rows": [{"origin": "broker-direct", "quality": "live"}], "count": 1}

    async def fake_get(path, params=None):
        return payload

    app = _App()
    register(app, fake_get)
    assert await app.tools["get_trade_fills"]() is payload
    import backend.mcp.kite_server as ks
    assert "get_trade_fills" in [t.name for t in ks.app._tool_manager.list_tools()]
    assert "get_trade_history" in [t.name for t in ks.app._tool_manager.list_tools()]
