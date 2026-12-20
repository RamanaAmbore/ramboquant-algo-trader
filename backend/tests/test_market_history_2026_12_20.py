"""Append-only market summary/outlook history: writer rules, persist hook, route, MCP tool."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

pytestmark = [pytest.mark.asyncio, pytest.mark.filterwarnings("ignore::pytest.PytestWarning")]


def _resp(content="c", by=None, day="2026-12-19"):
    return SimpleNamespace(content=content, cycle_date=day, generated_by=by)


@pytest_asyncio.fixture
async def fac():
    import backend.api.models_market_history as m
    from backend.api.database import Base
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as c:
        await c.run_sync(lambda sc: Base.metadata.create_all(
            sc, tables=[m.MarketReportHistory.__table__, m.MarketOutlookHistory.__table__]))
    yield async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    await eng.dispose()


async def _rows(fac, kind="report"):
    from backend.api.helpers.market_history import _model_for
    async with fac() as s:
        return (await s.execute(select(_model_for(kind)))).scalars().all()


async def test_ai_replaces_digest_same_day(fac):
    from backend.api.helpers.market_history import write_market_history as w
    assert await w("report", _resp("d", "digest"), fac)
    assert await w("report", _resp("a", None), fac)
    r = await _rows(fac)
    assert len(r) == 1 and r[0].content == "a" and r[0].generated_by == "ai"
    assert r[0].cycle_date == date(2026, 12, 19)


async def test_digest_never_replaces_ai(fac):
    from backend.api.helpers.market_history import write_market_history as w
    await w("report", _resp("a", "ai"), fac)
    await w("report", _resp("d", "digest"), fac)
    r = await _rows(fac)
    assert len(r) == 1 and r[0].content == "a" and r[0].generated_by == "ai"


async def test_idempotent_rewrite_and_new_day_appends(fac):
    from backend.api.helpers.market_history import write_market_history as w
    await w("outlook", _resp("x"), fac)
    await w("outlook", _resp("x"), fac)
    await w("outlook", _resp("y", day="2026-12-20"), fac)
    r = await _rows(fac, "outlook")
    assert sorted(x.content for x in r) == ["x", "y"]
    assert await _rows(fac, "report") == []


async def test_history_failure_never_raises_and_main_persist_succeeds(monkeypatch):
    import backend.api.helpers.market_history as mh
    from backend.api.background_tasks import market_content as mc

    def boom():
        raise RuntimeError("db down")
    monkeypatch.setattr("backend.api.database.async_session", boom)
    assert await mh.write_market_history("report", _resp()) is False

    # main persist: stub session so only the history write path is exercised
    class _S:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, *a): return None
        def add(self, *a): pass
        async def commit(self): pass
    monkeypatch.setattr("backend.api.database.async_session", lambda: _S())
    r = SimpleNamespace(content="c", cycle_date="2026-12-19", refreshed_at="t", generated_by="ai")
    assert await mc._save_market_row(r) is True


async def test_id1_readers_unchanged():
    import inspect
    from backend.api.background_tasks import market_content as mc
    src = inspect.getsource(mc)
    assert src.count("s.get(MarketReport, 1)") >= 4 and src.count("s.get(MarketOutlook, 1)") >= 3
    assert "history" not in inspect.getsource(mc._load_market_from_db)


async def test_route_shape_cap_and_bad_kind(fac, monkeypatch):
    import backend.api.routes.market_history as rt
    from backend.api.helpers.market_history import write_market_history as w
    await w("report", _resp("a", "ai", "2026-12-18"), fac)
    await w("report", _resp("b", "digest", "2026-12-19"), fac)
    monkeypatch.setattr(rt, "async_session", fac)
    out = await rt.query_market_history("report", 10**6)
    assert out.limit == rt.MAX_LIMIT and [x.cycle_date for x in out.rows] == ["2026-12-19", "2026-12-18"]
    assert out.rows[1].generated_by == "ai"
    from litestar.exceptions import HTTPException
    with pytest.raises(HTTPException):
        await rt.query_market_history("nope")
    guards = rt.MarketHistoryController.list_market_history.guards
    assert guards  # cap_guard("view_audit")


class _App:
    def __init__(self):
        self.tools = {}

    def tool(self):
        def deco(fn):
            self.tools[fn.__name__] = fn
            return fn
        return deco


async def test_mcp_tool_and_wiring():
    from backend.mcp.market_history_tools import register, TOOL_NAMES
    calls = []

    async def fake_get(path, params=None):
        calls.append((path, params))
        return None
    app = _App()
    register(app, fake_get)
    out = await app.tools["get_market_history"](kind="bogus", limit=10**6)
    assert calls[0] == ("/api/admin/history/market-history", {"kind": "report", "limit": 400})
    assert out["rows"] == []
    import backend.mcp.kite_server as ks
    assert "get_market_history" in [t.name for t in ks.app._tool_manager.list_tools()]
    from backend.api.algo.lab_chat import allowed_mcp_tools
    assert any(n.endswith("get_market_history") for n in allowed_mcp_tools())
    assert TOOL_NAMES == ("get_market_history",)
