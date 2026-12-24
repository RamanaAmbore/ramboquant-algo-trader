"""#48(c): dev persists the proxied prod market/outlook payload into its own rows."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import msgspec
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.api.helpers import dev_content_persist as dp
from backend.api.helpers import dev_content_proxy as proxy
from backend.api.schemas import MarketOutlookResponse, MarketResponse

pytestmark = [pytest.mark.asyncio, pytest.mark.filterwarnings("ignore::pytest.PytestWarning")]


@pytest_asyncio.fixture
async def fac():
    from backend.api.database import Base
    from backend.api.models import MarketOutlook, MarketReport
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as c:
        await c.run_sync(lambda sc: Base.metadata.create_all(
            sc, tables=[MarketReport.__table__, MarketOutlook.__table__]))
    yield async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    await eng.dispose()


def _p(content="c", day="2026-12-24", by=None):
    return SimpleNamespace(content=content, cycle_date=day, refreshed_at="r", generated_by=by)


async def _row(fac, kind):
    from backend.api.models import MarketOutlook, MarketReport
    async with fac() as s:
        return await s.get(MarketReport if kind == "market" else MarketOutlook, 1)


@pytest.mark.parametrize("kind", ["market", "outlook"])
async def test_first_copy_is_persisted(fac, kind):
    assert await dp.persist_proxied(kind, _p("prod copy"), fac) is True
    r = await _row(fac, kind)
    assert r.content == "prod copy" and r.cycle_date == "2026-12-24" and r.refreshed_at == "r"


async def test_older_unrelated_row_is_replaced_by_newer_prod_copy(fac):
    await dp.persist_proxied("market", _p("old", "2026-12-10"), fac)
    assert await dp.persist_proxied("market", _p("new", "2026-12-24"), fac)
    assert (await _row(fac, "market")).content == "new"


async def test_never_overwrites_a_newer_row(fac):
    await dp.persist_proxied("outlook", _p("newer", "2026-12-25"), fac)
    assert await dp.persist_proxied("outlook", _p("older", "2026-12-24"), fac) is False
    assert (await _row(fac, "outlook")).content == "newer"


async def test_idempotent_same_copy(fac):
    assert await dp.persist_proxied("market", _p("x"), fac) is True
    assert await dp.persist_proxied("market", _p("x"), fac) is False


async def test_prod_digest_never_replaces_ai_copy_same_cycle(fac):
    await dp.persist_proxied("market", _p("ai", by="ai"), fac)
    assert await dp.persist_proxied("market", _p("digest", by="digest"), fac) is False
    assert (await _row(fac, "market")).content == "ai"
    # but an AI copy replaces a digest of the same cycle
    await dp.persist_proxied("market", _p("ai2", by="ai"), fac)
    assert (await _row(fac, "market")).content == "ai2"


async def test_db_failure_never_raises():
    bad = lambda: (_ for _ in ()).throw(RuntimeError("db down"))  # noqa: E731
    assert await dp.persist_proxied("market", _p(), bad) is False


async def test_not_run_on_prod():
    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch("backend.api.database.async_session") as sess:
        assert await dp.persist_proxied("market", _p()) is False
    sess.assert_not_called()


async def test_fetch_from_prod_persists_only_on_success(monkeypatch):
    proxy._reset_for_tests()
    body = msgspec.json.encode(MarketOutlookResponse(
        content="live outlook", cycle_date="2026-12-24", refreshed_at="r"))
    calls = []

    async def _persist(kind, payload, session_factory=None):
        calls.append((kind, payload.content))
        return True

    monkeypatch.setattr(dp, "persist_proxied", _persist)

    class _C:
        def __init__(self, ok): self.ok = ok
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, url):
            if not self.ok:
                raise httpx.ConnectError("down")
            return httpx.Response(200, content=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(proxy.httpx, "AsyncClient", lambda **kw: _C(True))
    out = await proxy.fetch_from_prod("/api/market/outlook", MarketOutlookResponse, persist="outlook")
    assert out.source == "live" and calls == [("outlook", "live outlook")]

    monkeypatch.setattr(proxy.httpx, "AsyncClient", lambda **kw: _C(False))
    out = await proxy.fetch_from_prod("/api/market/outlook", MarketOutlookResponse, persist="outlook")
    assert out.source == "snapshot-fallback" and len(calls) == 1   # frozen copy not re-persisted


async def test_dev_routes_request_persistence():
    from backend.api.routes import market as m
    seen = {}

    async def _fetch(path, typ, is_valid=None, persist=None):
        seen[path] = persist
        return typ(content="c", cycle_date="2026-12-24", refreshed_at="r")

    with patch("backend.api.helpers.dev_content_proxy.fetch_from_prod", _fetch):
        await m._dev_market_content()
        await m._dev_outlook_content()
    assert seen == {"/api/market": "market", "/api/market/outlook": "outlook"}
