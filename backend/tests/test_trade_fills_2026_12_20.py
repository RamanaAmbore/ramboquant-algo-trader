"""Per-fill trade log (`trade_fills`) — writer, origin attribution, poll gates.

Real sqlite DB with the real models (JSONB/ARRAY compiled as JSON for sqlite);
broker rows are recorded-shape dicts (Kite `trades()` shape, Dhan normalised
shape) — no broker adapter is mocked.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

pytestmark = [pytest.mark.asyncio, pytest.mark.filterwarnings("ignore::pytest.PytestWarning")]

RAW = "ZG0790"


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
    register_accounts([RAW, "ZJ6294", "DH3747"])
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    names = ("agents", "strategies", "algo_orders", "algo_order_events", "trade_fills")
    async with eng.begin() as c:
        await c.run_sync(lambda sc: Base.metadata.create_all(sc, tables=[Base.metadata.tables[n] for n in names]))
    yield async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    await eng.dispose()


def _kite(trade_id, order_id, qty=75, price=101.5, side="BUY", ts=None):
    """Recorded Kite trades() row shape (fill_timestamp is a naive IST datetime)."""
    ts = ts or (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).replace(tzinfo=None)
    return {"trade_id": trade_id, "order_id": order_id, "exchange": "NFO",
            "tradingsymbol": "NIFTY26DEC25000CE", "product": "NRML", "average_price": price,
            "quantity": qty, "transaction_type": side, "fill_timestamp": ts,
            "exchange_timestamp": ts, "order_timestamp": ts}


async def _seed(factory, **kw):
    from backend.api.models import AlgoOrder
    kw.setdefault("account", RAW)
    kw.setdefault("symbol", "NIFTY26DEC25000CE")
    kw.setdefault("transaction_type", "BUY")
    kw.setdefault("quantity", 75)
    kw.setdefault("mode", "live")
    kw.setdefault("created_at", datetime.now(timezone.utc))
    async with factory() as s:
        o = AlgoOrder(**kw)
        s.add(o)
        await s.commit()
        return o.id


async def _fills(factory):
    from backend.api.models_trade_fills import TradeFill
    async with factory() as s:
        return (await s.execute(select(TradeFill).order_by(TradeFill.trade_id))).scalars().all()


async def _record(factory, rows, raw=RAW, broker="kite"):
    from backend.api.algo.trade_fills import record_account_fills
    async with factory() as s:
        return await record_account_fills(s, broker, raw, rows)


@pytest.fixture
def no_grace(monkeypatch):
    import backend.api.algo.trade_fills as tf
    monkeypatch.setattr(tf, "_UNRESOLVED_GRACE_S", 0.0)


# ── normalisation ───────────────────────────────────────────────────────

def test_kite_naive_ist_timestamp_is_localised_and_session_dated():
    from backend.api.algo.trade_fills import normalise_fill
    ts = datetime(2026, 12, 18, 10, 30, 0)      # naive IST
    f = normalise_fill("kite", _kite("T1", "O1", ts=ts), datetime(2026, 12, 18, 5, 0, 5, tzinfo=timezone.utc))
    assert f["filled_at"] == datetime(2026, 12, 18, 5, 0, 0, tzinfo=timezone.utc)
    assert str(f["session_date"]) == "2026-12-18" and f["quality"] == "live"


def test_late_capture_marks_delayed_and_after_midnight_belongs_to_prior_session():
    from backend.api.algo.trade_fills import normalise_fill
    ts = datetime(2026, 12, 19, 0, 10, 0)       # 00:10 IST, MCX tail
    f = normalise_fill("kite", _kite("T1", "O1", ts=ts), datetime(2026, 12, 19, 1, 0, tzinfo=timezone.utc))
    assert str(f["session_date"]) == "2026-12-18" and f["quality"] == "delayed"


def test_dhan_shape_string_timestamp_and_raw_product():
    from backend.api.algo.trade_fills import normalise_fill
    row = {"trade_id": "D1", "order_id": "DO1", "tradingsymbol": "GOLDM26DECFUT", "exchange": "MCX",
           "transaction_type": "SELL", "quantity": 100, "average_price": 75000.0,
           "exchange_timestamp": "2026-12-18 21:00:00", "_raw": {"productType": "INTRADAY"}}
    f = normalise_fill("dhan", row, datetime(2026, 12, 18, 15, 30, 5, tzinfo=timezone.utc))
    assert f["filled_at"] == datetime(2026, 12, 18, 15, 30, tzinfo=timezone.utc) and f["product"] == "INTRADAY"


@pytest.mark.parametrize("patch_", [{"trade_id": ""}, {"quantity": 0}, {"average_price": 0}, {"transaction_type": "X"}])
def test_unusable_rows_are_dropped(patch_):
    from backend.api.algo.trade_fills import normalise_fill
    assert normalise_fill("kite", {**_kite("T1", "O1"), **patch_}, datetime.now(timezone.utc)) is None


# ── idempotency / partial fills / masking ───────────────────────────────

async def test_repeated_polls_are_idempotent_and_partials_are_distinct(factory, no_grace):
    rows = [_kite("T1", "O1", qty=25), _kite("T2", "O1", qty=50)]
    s1 = await _record(factory, rows)
    s2 = await _record(factory, rows)
    s3 = await _record(factory, rows + [_kite("T3", "O1", qty=25)])
    assert (s1["inserted"], s2["inserted"], s2["new"], s3["inserted"]) == (2, 0, 0, 1)
    assert [f.trade_id for f in await _fills(factory)] == ["T1", "T2", "T3"]


async def test_on_conflict_do_nothing_backstop(factory, no_grace):
    from backend.api.algo.trade_fills import insert_fills
    await _record(factory, [_kite("T1", "O1")])
    f = (await _fills(factory))[0]
    dup = {c: getattr(f, c) for c in ("broker", "account_key", "trade_id", "order_id", "exchange", "symbol",
           "product", "side", "quantity", "price", "filled_at", "session_date", "origin", "source", "quality")}
    async with factory() as s:
        assert await insert_fills(s, [dup]) == 0
    assert len(await _fills(factory)) == 1


async def test_account_is_stored_masked_never_raw(factory, no_grace):
    await _record(factory, [_kite("T1", "O1")])
    f = (await _fills(factory))[0]
    assert f.account_key == "ZG####" and RAW not in json.dumps(
        {c.name: str(getattr(f, c.name)) for c in f.__table__.columns})


async def test_unregistered_account_is_not_written(factory, no_grace):
    st = await _record(factory, [_kite("T1", "O1")], raw="ZZ0001")
    assert st["inserted"] == 0 and st["skipped"] == 1 and await _fills(factory) == []


# ── origin attribution ──────────────────────────────────────────────────

async def _agent(factory, name="loss-guard"):
    from backend.api.models import Agent
    async with factory() as s:
        a = Agent(slug=name, name=name)
        s.add(a)
        await s.commit()
        return a.id


async def test_origin_agent_manual_superseded_event_orphan_fuzzy_direct(factory, no_grace):
    from backend.api.algo.trade_fills import FUZZY_BIND_MARKER, ORPHAN_DETAIL_PREFIX
    from backend.api.models import AlgoOrderEvent
    aid = await _agent(factory, "expiry-close")
    await _seed(factory, broker_order_id="OA", agent_id=aid)
    await _seed(factory, broker_order_id="OM")                                            # no agent -> manual
    sup = await _seed(factory, broker_order_id="OS2", agent_id=aid,
                      superseded_broker_order_ids_json=json.dumps(["OS1"]))               # chase cancel-and-replace
    ev = await _seed(factory, broker_order_id="OE-now", agent_id=aid)
    async with factory() as s:
        s.add(AlgoOrderEvent(order_id=ev, kind="placed", broker_order_id_at_event="OE-old"))
        await s.commit()
    await _seed(factory, broker_order_id="OO", detail=ORPHAN_DETAIL_PREFIX + "dhan: FILLED @10")
    await _seed(factory, broker_order_id="OF", agent_id=aid, detail=f"x {FUZZY_BIND_MARKER}")
    rows = [_kite(f"T{i}", o) for i, o in enumerate(["OA", "OM", "OS1", "OE-old", "OO", "OF", "NOPE"])]
    await _record(factory, rows)
    got = {f.order_id: (f.origin, f.algo_order_id) for f in await _fills(factory)}
    assert got["OA"][0] == "agent:expiry-close" and got["OA"][1] is not None
    assert got["OM"][0] == "manual-platform"
    assert got["OS1"] == ("agent:expiry-close", sup)
    assert got["OE-old"] == ("agent:expiry-close", ev)
    assert got["OO"] == ("broker-direct", None)
    assert got["OF"][0] == "unknown"
    assert got["NOPE"] == ("broker-direct", None)


async def test_other_account_and_non_live_orders_never_match(factory, no_grace):
    await _seed(factory, broker_order_id="OX", account="ZJ6294")
    await _seed(factory, broker_order_id="OP", mode="paper")
    await _record(factory, [_kite("T1", "OX"), _kite("T2", "OP")])
    assert {f.origin for f in await _fills(factory)} == {"broker-direct"}


async def test_unresolved_fill_is_held_until_grace_then_broker_direct(factory, monkeypatch):
    import backend.api.algo.trade_fills as tf
    monkeypatch.setattr(tf, "_UNRESOLVED_GRACE_S", 45.0)
    st = await _record(factory, [_kite("T1", "LATE")])
    assert st["held"] == 1 and await _fills(factory) == []
    await _seed(factory, broker_order_id="LATE")           # broker_order_id lands after the fill was polled
    st = await _record(factory, [_kite("T1", "LATE")])
    assert st["inserted"] == 1 and (await _fills(factory))[0].origin == "manual-platform"


# ── poll gates ──────────────────────────────────────────────────────────

def _gates(monkeypatch, *, prod=True, idle=False, open_=True, accounts=(RAW,), fetch=None, factory=None):
    import backend.api.background as bg
    import backend.api.background_tasks.trade_fill_poll as poll
    import backend.brokers.registry as reg
    import backend.shared.helpers.alert_utils as au
    import backend.shared.helpers.utils as u
    monkeypatch.setattr(u, "is_prod_branch", lambda: prod)
    monkeypatch.setattr(u, "is_engine_idle", lambda: idle)
    monkeypatch.setattr(bg, "_resolve_market_status_today", AsyncMock())
    monkeypatch.setattr(bg, "is_any_segment_open_cached", lambda *a, **k: open_)
    monkeypatch.setattr(reg, "_loaded_accounts", lambda: list(accounts))
    monkeypatch.setattr(au, "warm_manual_agent_id_cache", AsyncMock())
    if fetch is not None:
        monkeypatch.setattr(poll, "_fetch_account_trades", fetch)
    if factory is not None:
        import backend.api.database as db
        monkeypatch.setattr(db, "async_session", factory)
    return poll


async def test_non_prod_is_a_noop_and_never_touches_the_broker(factory, monkeypatch):
    fetch = AsyncMock(return_value=("kite", [_kite("T1", "O1")]))
    poll = _gates(monkeypatch, prod=False, fetch=fetch, factory=factory)
    assert (await poll.poll_once())["skipped"] is True
    fetch.assert_not_called()
    assert await _fills(factory) == []


async def test_closed_hours_skip_but_one_sweep_on_open_to_closed_transition(factory, monkeypatch, no_grace):
    fetch = AsyncMock(return_value=("kite", [_kite("T1", "O1")]))
    poll = _gates(monkeypatch, open_=False, fetch=fetch, factory=factory)
    assert (await poll.poll_once())["skipped"] is True and fetch.call_count == 0
    poll._POLL_STATE["was_open"] = True                      # market was open on the previous tick
    assert (await poll.poll_once())["inserted"] == 1 and fetch.call_count == 1
    assert (await poll.poll_once())["skipped"] is True and fetch.call_count == 1


async def test_open_market_records_and_repeat_is_idempotent(factory, monkeypatch, no_grace):
    fetch = AsyncMock(return_value=("kite", [_kite("T1", "O1"), _kite("T2", "O1")]))
    poll = _gates(monkeypatch, fetch=fetch, factory=factory)
    assert (await poll.poll_once())["inserted"] == 2
    assert (await poll.poll_once())["inserted"] == 0
    assert len(await _fills(factory)) == 2


async def test_one_account_failure_degrades_only_that_account(factory, monkeypatch, no_grace, caplog):
    async def fetch(acct):
        if acct == "ZJ6294":
            raise RuntimeError("boom ZJ6294")
        return "kite", [_kite("T1", "O1")]
    poll = _gates(monkeypatch, accounts=("ZJ6294", RAW), fetch=fetch, factory=factory)
    res = await poll.poll_once()
    assert (res["failed"], res["inserted"]) == (1, 1)
    assert "ZJ6294" not in caplog.text


async def test_groww_is_not_covered_and_skipped(monkeypatch):
    import backend.brokers.registry as reg
    from backend.api.background_tasks.trade_fill_poll import _fetch_account_trades
    monkeypatch.setattr(reg, "_broker_id_for", lambda a: "groww")
    assert await _fetch_account_trades("GR87DF") == ("", [])


def test_interval_has_a_floor(monkeypatch):
    import backend.api.background_tasks.trade_fill_poll as poll
    monkeypatch.setattr(poll, "get_int", lambda k, d: 1)
    assert poll._interval_seconds() == 10


# ── SSOT guard: a fill LOG, never a NAV / P&L input ─────────────────────

def test_no_pnl_or_nav_module_imports_trade_fills():
    root = Path(__file__).resolve().parents[1] / "api"
    guarded = [root / "algo" / "nav.py", root / "algo" / "pnl_math.py", root / "algo" / "pnl_history.py",
               root / "algo" / "daily_snapshot.py", *root.glob("routes/positions*.py"),
               *root.glob("routes/holdings*.py"), *root.glob("algo/daily_snapshot*.py")]
    assert guarded
    rx = re.compile(r"models_trade_fills|\bTradeFill\b|\btrade_fills\b")
    bad = [str(p.name) for p in set(guarded) if p.exists() and rx.search(p.read_text())]
    assert not bad, f"NAV/P&L modules must not read trade_fills: {bad}"


def test_orders_postback_fuzzy_bind_leaves_marker():
    src = (Path(__file__).resolve().parents[1] / "api" / "routes" / "orders_postback.py").read_text()
    assert "FUZZY_BIND_MARKER" in src
