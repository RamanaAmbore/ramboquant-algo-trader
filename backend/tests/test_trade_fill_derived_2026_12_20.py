"""Groww fills derived from the CACHED order book (slice 7). No broker adapter call is
made or mocked: rows are real `OrderRow` structs in the real in-process orders cache."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

# Imported at collection so conftest's `_GUARDED_MODULE_STATE` snapshots their module state
# (a module first imported inside a test is not in sys.modules when the snapshot is taken).
import backend.api.algo.trade_fills  # noqa: E402,F401
import backend.api.background_tasks.trade_fill_poll  # noqa: E402,F401

pytestmark = [pytest.mark.asyncio, pytest.mark.filterwarnings("ignore::pytest.PytestWarning")]

GR = "GR87DF"
KITE = "ZG0790"


@compiles(JSONB, "sqlite")
def _jsonb_sqlite(t, c, **k):
    return "JSON"


@compiles(ARRAY, "sqlite")
def _array_sqlite(t, c, **k):
    return "JSON"


@pytest_asyncio.fixture
async def factory():
    import backend.api.models  # noqa: F401
    import backend.api.models_trade_fills  # noqa: F401
    from backend.api.database import Base
    from backend.shared.helpers.utils import register_accounts
    register_accounts([KITE, GR, "ZJ6294"])
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    names = ("agents", "strategies", "algo_orders", "algo_order_events", "trade_fills", "market_report", "news_headlines")
    async with eng.begin() as c:
        await c.run_sync(lambda sc: Base.metadata.create_all(sc, tables=[Base.metadata.tables[n] for n in names]))
    yield async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    await eng.dispose()


@pytest.fixture(autouse=True)
def seams(monkeypatch):
    import backend.api.algo.trade_fill_context as tc
    monkeypatch.setattr(tc, "_tick_ltp", lambda sym: None)

    async def prev(*a):
        return None
    monkeypatch.setattr(tc, "_prev_close", prev)
    from backend.api import cache
    cache.invalidate("orders")
    cache.invalidate("positions")
    yield
    cache.invalidate("orders")


@pytest.fixture
def no_grace(monkeypatch):
    import backend.api.algo.trade_fills as tf
    monkeypatch.setattr(tf, "_UNRESOLVED_GRACE_S", 0.0)


def _order(oid="GO1", filled=10, avg=101.5, account=GR, ago_s=5.0, side="BUY", qty=25, **kw):
    from backend.api.schemas import OrderRow
    ts = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30) - timedelta(seconds=ago_s)).replace(tzinfo=None)
    base = dict(order_id=oid, account=account, exchange="NSE", tradingsymbol="RELIANCE", transaction_type=side,
                quantity=qty, pending_quantity=qty - filled, filled_quantity=filled, price=0.0, trigger_price=0.0,
                average_price=avg, status="OPEN", order_type="MARKET", product="CNC", variety="regular",
                order_timestamp=ts.isoformat(), exchange_timestamp=ts.isoformat())
    return OrderRow(**{**base, **kw})


async def _record(factory, rows, age=1.0, account=GR):
    from backend.api.algo.trade_fill_derived import record_derived_fills
    async with factory() as s:
        return await record_derived_fills(s, account, rows, age)


async def _fills(factory):
    from backend.api.models_trade_fills import TradeFill
    async with factory() as s:
        return (await s.execute(select(TradeFill).order_by(TradeFill.id))).scalars().all()


async def test_first_increase_is_one_derived_row_at_average_price(factory, no_grace):
    st = await _record(factory, [_order(filled=10)])
    f = (await _fills(factory))[0]
    assert st["inserted"] == 1
    assert (f.broker, f.source, f.trade_id, f.order_id, f.quantity, float(f.price), f.side) == \
        ("groww", "derived_from_order", "GO1:10", "GO1", 10, 101.5, "BUY")
    assert f.account_key == "G1####" or f.account_key.startswith("G")
    assert f.quality == "live" and f.origin == "broker-direct"


async def test_repeated_polls_are_idempotent_and_partial_increases_add_deltas(factory, no_grace):
    await _record(factory, [_order(filled=10)])
    assert (await _record(factory, [_order(filled=10)]))["inserted"] == 0
    assert (await _record(factory, [_order(filled=10)]))["inserted"] == 0
    await _record(factory, [_order(filled=25, avg=102.0)])
    assert (await _record(factory, [_order(filled=25, avg=102.0)]))["inserted"] == 0
    got = [(f.trade_id, f.quantity, float(f.price)) for f in await _fills(factory)]
    assert got == [("GO1:10", 10, 101.5), ("GO1:25", 15, 102.0)]


async def test_a_jump_across_several_increments_between_polls_is_one_delta_row(factory, no_grace):
    await _record(factory, [_order(filled=5)])
    await _record(factory, [_order(filled=22)])
    assert [(f.trade_id, f.quantity) for f in await _fills(factory)] == [("GO1:5", 5), ("GO1:22", 17)]


async def test_unfilled_other_account_unverified_and_priceless_rows_are_ignored(factory, no_grace):
    rows = [_order("A", filled=0), _order("B", filled=5, account=KITE), _order("C", filled=5, qty_unverified=True),
            _order("D", filled=5, avg=0.0), _order("E", filled=5, side="HOLD")]
    st = await _record(factory, rows)
    assert st["inserted"] == 0 and st["held"] == 1 and await _fills(factory) == []


async def test_origin_uses_the_same_resolver_as_poll_rows(factory, no_grace):
    from backend.api.models import Agent, AlgoOrder
    async with factory() as s:
        a = Agent(slug="expiry-close", name="expiry-close")
        s.add(a)
        await s.commit()
        s.add(AlgoOrder(account=GR, symbol="RELIANCE", transaction_type="BUY", quantity=25, mode="live",
                        broker_order_id="GO1", agent_id=a.id, created_at=datetime.now(timezone.utc)))
        await s.commit()
    await _record(factory, [_order("GO1", filled=10), _order("GO2", filled=3)])
    got = {f.order_id: f.origin for f in await _fills(factory)}
    assert got == {"GO1": "agent:expiry-close", "GO2": "broker-direct"}


async def test_unresolved_origin_is_held_for_grace_like_poll_rows(factory, monkeypatch):
    import backend.api.algo.trade_fills as tf
    monkeypatch.setattr(tf, "_UNRESOLVED_GRACE_S", 45.0)
    st = await _record(factory, [_order(filled=10)])
    assert st["held"] == 1 and await _fills(factory) == []


async def test_quality_follows_timing_and_cache_age(factory, no_grace):
    await _record(factory, [_order("F", filled=1, ago_s=5)], age=1.0)
    await _record(factory, [_order("OLD", filled=1, ago_s=600)], age=1.0)
    await _record(factory, [_order("STALE", filled=1, ago_s=5)], age=400.0)
    await _record(factory, [_order("NOTS", filled=1, order_timestamp="", exchange_timestamp="")], age=1.0)
    q = {f.order_id: f.quality for f in await _fills(factory)}
    assert q == {"F": "live", "OLD": "delayed", "STALE": "delayed", "NOTS": "delayed"}


async def test_unregistered_account_is_not_written(factory, no_grace):
    st = await _record(factory, [_order(account="GX0000", filled=4)], account="GX0000")
    assert st["inserted"] == 0 and st["skipped"] == 1 and await _fills(factory) == []


async def test_derived_rows_carry_a_context_and_no_account_id(factory, no_grace):
    import json
    await _record(factory, [_order(filled=10)])
    f = (await _fills(factory))[0]
    assert f.context["v"] == 1 and GR not in json.dumps(f.context)


# ── poll integration: cache-only, no broker call ────────────────────────

def _poll_env(monkeypatch, factory, accounts):
    import backend.api.background as bg
    import backend.api.database as db
    import backend.brokers.registry as reg
    import backend.shared.helpers.alert_utils as au
    import backend.shared.helpers.utils as u
    monkeypatch.setattr(u, "is_prod_branch", lambda: True)
    monkeypatch.setattr(u, "is_engine_idle", lambda: False)
    monkeypatch.setattr(bg, "_resolve_market_status_today", AsyncMock())
    monkeypatch.setattr(bg, "is_any_segment_open_cached", lambda *a, **k: True)
    monkeypatch.setattr(reg, "_loaded_accounts", lambda: list(accounts))
    monkeypatch.setattr(reg, "_broker_id_for", lambda a: "groww" if a == GR else "zerodha_kite")
    monkeypatch.setattr(au, "warm_manual_agent_id_cache", AsyncMock())
    monkeypatch.setattr(db, "async_session", factory)
    boom = MagicMock(side_effect=AssertionError("Groww poll must not call the broker"))
    monkeypatch.setattr(reg, "get_broker", boom)
    import backend.api.routes.orders_helpers as oh
    monkeypatch.setattr(oh, "_broker_order_snapshot", boom)
    monkeypatch.setattr(oh, "_fetch_orders", boom)
    return boom


async def test_poll_derives_groww_from_the_cached_orders_without_any_broker_call(factory, monkeypatch, no_grace):
    from backend.api import cache
    from backend.api.schemas import OrdersResponse
    import backend.api.background_tasks.trade_fill_poll as poll
    boom = _poll_env(monkeypatch, factory, [GR])
    cache.put("orders", OrdersResponse(rows=[_order(filled=10)], refreshed_at="x"), 15)
    assert (await poll.poll_once())["inserted"] == 1
    assert (await poll.poll_once())["inserted"] == 0
    boom.assert_not_called()
    assert [f.trade_id for f in await _fills(factory)] == ["GO1:10"]


async def test_poll_with_a_cold_orders_cache_does_nothing(factory, monkeypatch, no_grace):
    import backend.api.background_tasks.trade_fill_poll as poll
    boom = _poll_env(monkeypatch, factory, [GR])
    assert (await poll.poll_once())["inserted"] == 0
    boom.assert_not_called()


async def test_a_groww_failure_does_not_break_the_kite_account(factory, monkeypatch, no_grace):
    import backend.api.background_tasks.trade_fill_poll as poll
    _poll_env(monkeypatch, factory, [GR, KITE])

    async def fetch(acct):
        return ("", []) if acct == GR else ("kite", [{
            "trade_id": "T1", "order_id": "O1", "exchange": "NFO", "tradingsymbol": "NIFTY26DEC25000CE",
            "product": "NRML", "average_price": 10.0, "quantity": 75, "transaction_type": "BUY",
            "fill_timestamp": (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).replace(tzinfo=None)}])
    monkeypatch.setattr(poll, "_fetch_account_trades", fetch)
    monkeypatch.setattr(poll, "_orders_snapshot", MagicMock(side_effect=RuntimeError("cache exploded")))
    res = await poll.poll_once()
    assert res["failed"] == 1 and res["inserted"] == 1


def test_derived_module_makes_no_broker_call():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "api" / "algo" / "trade_fill_derived.py").read_text()
    for banned in ("get_broker", ".orders(", "_broker_order_snapshot", "get_or_fetch(", "_fetch_orders"):
        assert banned not in src, banned


async def test_filled_at_is_the_observation_time_not_the_orders_own_timestamp(factory, no_grace):
    """A resting limit order placed long ago, partially filled now: the order timestamp is the
    placement time, so using it would misdate the fill. The row is dated to the cache frame."""
    before = datetime.now(timezone.utc)
    await _record(factory, [_order("LIM", filled=3, ago_s=7200)], age=2.0)
    f = (await _fills(factory))[0]
    at = f.filled_at if f.filled_at.tzinfo else f.filled_at.replace(tzinfo=timezone.utc)
    assert before - timedelta(seconds=10) <= at <= datetime.now(timezone.utc) and f.quality == "delayed"
