"""trade_fills reconcile against the Kite Console tradebook (slice 6).

Real sqlite DB + real models. Console rows use the shape recorded from the real
`broker_pnl_history` (report_type='tradebook'); the exchange->Kite order-id map is
the real `daily_book` kind='trades' payload shape (raw Kite `trades()` row).
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

pytestmark = [pytest.mark.asyncio, pytest.mark.filterwarnings("ignore::pytest.PytestWarning")]

RAW = "ZG0790"
SYM = "GOLDM26DEC125000CE"
D = date(2026, 12, 18)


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
    register_accounts([RAW, "ZJ6294"])
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    names = ("agents", "strategies", "algo_orders", "algo_order_events", "trade_fills",
             "broker_pnl_history", "daily_book", "settings")
    async with eng.begin() as c:
        await c.run_sync(lambda sc: Base.metadata.create_all(sc, tables=[Base.metadata.tables[n] for n in names]))
    yield async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    await eng.dispose()


async def _console(factory, trade_id, xo, *, qty="10.000000", price="1571.000000", side="sell",
                   when="2026-12-18T20:43:56", account="ZG####", symbol=SYM, broker="kite", day=D):
    from backend.api.models import BrokerPnlHistory
    raw = {"symbol": symbol, "exchange": "MCX", "order_id": xo, "trade_id": trade_id, "quantity": qty,
           "price": price, "trade_type": side, "trade_date": day.isoformat(), "order_execution_time": when,
           "segment": "COM", "expiry_date": "2026-12-29"}
    async with factory() as s:
        s.add(BrokerPnlHistory(broker=broker, account=account, segment="commodities", report_type="tradebook",
                               dedup_key=f"MCX:{xo}:{trade_id}", symbol=symbol, exchange="MCX",
                               trade_date=day, trade_id=trade_id, order_id=xo, raw_row=raw))
        await s.commit()


async def _book_trade(factory, trade_id, xo, kite_oid, account=RAW, symbol=SYM):
    from backend.api.models import DailyBook
    payload = {"trade_id": trade_id, "exchange_order_id": xo, "order_id": kite_oid, "quantity": 1,
               "average_price": 1571, "tradingsymbol": symbol, "transaction_type": "SELL", "exchange": "MCX"}
    async with factory() as s:
        s.add(DailyBook(date=D, account=account, segment="commodities", kind="trades", symbol=symbol,
                        payload_json=json.dumps(payload)))
        await s.commit()


async def _algo(factory, **kw):
    from backend.api.models import AlgoOrder
    kw.setdefault("account", RAW)
    kw.setdefault("symbol", SYM)
    kw.setdefault("transaction_type", "SELL")
    kw.setdefault("quantity", 10)
    kw.setdefault("mode", "live")
    kw.setdefault("created_at", datetime(2026, 12, 18, 15, 10, tzinfo=timezone.utc))
    async with factory() as s:
        o = AlgoOrder(**kw)
        s.add(o)
        await s.commit()
        return o.id


async def _agent(factory, name="loss-guard"):
    from backend.api.models import Agent
    async with factory() as s:
        a = Agent(slug=name, name=name)
        s.add(a)
        await s.commit()
        return a.id


async def _fills(factory):
    from backend.api.models_trade_fills import TradeFill
    async with factory() as s:
        return (await s.execute(select(TradeFill).order_by(TradeFill.trade_id))).scalars().all()


async def _run(factory, d=D, days=1):
    from backend.api.algo.trade_fill_reconcile import reconcile_trade_fills
    async with factory() as s:
        return await reconcile_trade_fills(d, days=days, session=s)


async def test_missing_fill_is_inserted_with_reconcile_provenance(factory):
    await _console(factory, "910570297", "635291331770279")
    st = await _run(factory)
    assert (st["console"], st["present"], st["inserted"]) == (1, 0, 1)
    f = (await _fills(factory))[0]
    assert (f.source, f.quality, f.context, f.broker) == ("reconcile", "backfilled", None, "kite")
    assert (f.account_key, f.trade_id, f.symbol, f.side, f.quantity, float(f.price)) == \
        ("ZG####", "910570297", SYM, "SELL", 10, 1571.0)
    assert f.filled_at.replace(tzinfo=None) == datetime(2026, 12, 18, 15, 13, 56) and f.session_date == D
    assert RAW not in json.dumps({c.name: str(getattr(f, c.name)) for c in f.__table__.columns})


async def test_idempotent_and_poll_row_with_different_order_id_format_is_not_duplicated(factory):
    from backend.api.algo.trade_fills import insert_fills
    await _console(factory, "910570297", "635291331770279")
    await _console(factory, "910570298", "635291331770279")
    async with factory() as s:       # poll row for the same trade: Kite order id, same trade_id
        await insert_fills(s, [{"broker": "kite", "account_key": "ZG####", "trade_id": "910570297",
                                "order_id": "2133943854901420032", "exchange": "MCX", "symbol": SYM,
                                "product": "NRML", "side": "SELL", "quantity": 10, "price": 1571.0,
                                "filled_at": datetime(2026, 12, 18, 15, 13, 56, tzinfo=timezone.utc),
                                "session_date": D, "origin": "agent:x", "source": "poll", "quality": "live"}])
    s1, s2 = await _run(factory), await _run(factory)
    assert (s1["present"], s1["inserted"], s2["present"], s2["inserted"]) == (1, 1, 2, 0)
    got = {f.trade_id: f for f in await _fills(factory)}
    assert len(got) == 2 and got["910570297"].source == "poll" and got["910570298"].source == "reconcile"


async def test_origin_resolves_through_the_daily_book_exchange_order_id_map(factory):
    aid = await _agent(factory, "expiry-close")
    ao = await _algo(factory, broker_order_id="2133943854901420032", agent_id=aid)
    await _algo(factory, broker_order_id="2133943854901420099", symbol="S2")           # manual
    await _console(factory, "T1", "XO1")
    await _console(factory, "T2", "XO2", symbol="S2")
    await _console(factory, "T3", "XO3", symbol="S3")
    await _console(factory, "T1b", "XO1")                                              # 2nd partial of the same order
    # daily_book keeps ONE trades row per (date, account, symbol): the map is sparse by design
    await _book_trade(factory, "T1", "XO1", "2133943854901420032")
    await _book_trade(factory, "T2", "XO2", "2133943854901420099", symbol="S2")
    await _book_trade(factory, "T3", "XO3", "2133943854901499999", symbol="S3")        # Kite id known, no platform order
    await _run(factory)
    got = {f.trade_id: (f.origin, f.algo_order_id, f.order_id) for f in await _fills(factory)}
    assert got["T1"] == ("agent:expiry-close", ao, "2133943854901420032")
    assert got["T2"][0] == "manual-platform"
    assert got["T3"][0] == "broker-direct"
    assert got["T1b"] == got["T1"]


async def test_unmapped_fill_is_unknown_never_guessed_broker_direct(factory):
    await _console(factory, "T1", "XO-unmapped")                                      # no daily_book snapshot at all
    await _run(factory)
    assert (await _fills(factory))[0].origin == "unknown"


async def test_unmapped_fill_with_one_matching_platform_order_uses_it(factory):
    aid = await _agent(factory, "expiry-close")
    await _algo(factory, broker_order_id="K-ONE", agent_id=aid)
    await _console(factory, "T1", "XO1")
    await _run(factory)
    assert (await _fills(factory))[0].origin == "agent:expiry-close"


async def test_unmapped_fill_with_ambiguous_platform_orders_stays_unknown(factory):
    aid = await _agent(factory, "expiry-close")
    await _algo(factory, broker_order_id="K-A", agent_id=aid)
    await _algo(factory, broker_order_id="K-B")
    await _console(factory, "T1", "XO1")
    await _run(factory)
    assert (await _fills(factory))[0].origin == "unknown"


async def test_other_account_other_broker_and_unregistered_masks_are_not_written(factory):
    await _console(factory, "D1", "XO1", broker="dhan", account="D1####")
    await _console(factory, "Z9", "XO9", account="ZQ####")                            # does not unmask to a registered account
    st = await _run(factory)
    assert st["inserted"] == 0 and st["skipped_accounts"] == 1 and await _fills(factory) == []


async def test_after_midnight_mcx_fill_belongs_to_the_previous_session(factory):
    await _console(factory, "T1", "XO1", when="2026-12-19T00:10:00", day=date(2026, 12, 19))
    await _console(factory, "T2", "XO2", when="2026-12-19T10:00:00", day=date(2026, 12, 19))   # next session
    st = await _run(factory)
    assert st["inserted"] == 1
    f = (await _fills(factory))[0]
    assert f.trade_id == "T1" and f.session_date == D


async def test_default_date_is_the_newest_console_session_and_window_covers_days(factory):
    await _console(factory, "T1", "XO1", day=date(2026, 12, 16), when="2026-12-16T20:00:00")
    await _console(factory, "T2", "XO2")
    from backend.api.algo.trade_fill_reconcile import reconcile_trade_fills
    async with factory() as s:
        st = await reconcile_trade_fills(None, days=1, session=s)
    assert st["to"] == "2026-12-18" and st["inserted"] == 1
    st = await _run(factory, days=3)
    assert st["inserted"] == 1 and {f.trade_id for f in await _fills(factory)} == {"T1", "T2"}


async def test_unusable_console_rows_are_dropped(factory):
    await _console(factory, "T1", "XO1", qty="0.000000")
    await _console(factory, "T2", "XO2", price="0")
    await _console(factory, "T3", "XO3", side="x")
    assert (await _run(factory))["inserted"] == 0


async def test_summary_is_logged_only_masked_and_never_via_the_alert_pipeline(factory, monkeypatch):
    import backend.api.algo.trade_fill_reconcile as rec
    log = MagicMock()
    monkeypatch.setattr(rec, "logger", log)
    await _run(factory)                                                                # nothing to do -> one INFO
    assert log.info.call_count == 1 and log.warning.call_count == 0
    await _console(factory, "T1", "XO1")
    await _run(factory)                                                                # insert -> one WARNING, plain
    assert log.warning.call_count == 1 and log.info.call_count == 1
    args, kwargs = log.warning.call_args
    assert "extra" not in kwargs and RAW not in " ".join(str(a) for a in args)
    await _run(factory)                                                                # all present -> one INFO
    assert log.info.call_count == 2 and log.warning.call_count == 1


async def test_reconcile_never_raises(monkeypatch):
    from backend.api.algo.trade_fill_reconcile import reconcile_trade_fills
    bad = MagicMock()
    bad.execute = AsyncMock(side_effect=RuntimeError("db down ZG0790"))
    st = await reconcile_trade_fills(D, session=bad)
    assert st["error"] == "RuntimeError" and st["inserted"] == 0


# ── scheduling ──────────────────────────────────────────────────────────

async def _set(factory, key, value):
    from backend.api.models import Setting
    async with factory() as s:
        s.add(Setting(category="task_markers", key=key, value_type="string", value=value,
                      default_value="", description=""))
        await s.commit()


def _gates(monkeypatch, factory, prod=True):
    import backend.api.database as db
    import backend.shared.helpers.settings as st
    import backend.shared.helpers.utils as u
    monkeypatch.setattr(u, "is_prod_branch", lambda: prod)
    monkeypatch.setattr(u, "is_engine_idle", lambda: False)
    monkeypatch.setattr(db, "async_session", factory)
    written: dict = {}

    async def set_string(key, value, **kw):
        written[key] = value
        from backend.api.models import Setting
        async with factory() as s:
            row = (await s.execute(select(Setting).where(Setting.key == key))).scalar_one_or_none()
            if row:
                row.value = value
            else:
                s.add(Setting(category="task_markers", key=key, value_type="string", value=value,
                              default_value="", description=""))
            await s.commit()
    monkeypatch.setattr(st, "set_string", set_string)
    return written


async def test_due_only_after_console_sync_advances_and_runs_once(factory, monkeypatch):
    from backend.api.algo.trade_fill_reconcile import DONE_THROUGH_KEY, LAST_SUMMARY_KEY, SYNCED_THROUGH_KEY, reconcile_if_due
    written = _gates(monkeypatch, factory)
    await _console(factory, "T1", "XO1")
    assert await reconcile_if_due() is None                          # sync marker never written -> not due
    await _set(factory, SYNCED_THROUGH_KEY, "2026-12-18")
    st = await reconcile_if_due()
    assert st["inserted"] == 1 and written[DONE_THROUGH_KEY] == "2026-12-18"
    assert json.loads(written[LAST_SUMMARY_KEY])["inserted"] == 1
    assert await reconcile_if_due() is None                          # same through-date -> not due again
    await _set(factory, "x", "y")
    from backend.api.models import Setting
    async with factory() as s:
        row = (await s.execute(select(Setting).where(Setting.key == SYNCED_THROUGH_KEY))).scalar_one()
        row.value = "2026-12-19"
        await s.commit()
    assert (await reconcile_if_due())["inserted"] == 0               # next day's sync -> runs again (idempotent)


async def test_non_prod_is_a_noop(factory, monkeypatch):
    from backend.api.algo.trade_fill_reconcile import SYNCED_THROUGH_KEY, reconcile_if_due
    _gates(monkeypatch, factory, prod=False)
    await _console(factory, "T1", "XO1")
    await _set(factory, SYNCED_THROUGH_KEY, "2026-12-18")
    assert await reconcile_if_due() is None and await _fills(factory) == []


def test_start_tasks_registers_the_poll_only(monkeypatch):
    import backend.api.background_tasks.trade_fill_poll as poll
    import backend.shared.helpers.tasks as tasks
    names: list[str] = []
    monkeypatch.setattr(tasks, "spawn_retained", lambda coro, name: (coro.close() if hasattr(coro, "close") else None, names.append(name))[1] or name)
    out = poll.start_tasks(lambda fn, name: _noop(name))
    assert names == ["bg-trade-fill-poll"] and len(out) == 1   # reconcile: market cycle (#131)


async def _noop(name):
    return None


def test_route_exposes_last_reconcile_summary_counts_only(monkeypatch):
    import backend.api.routes.trade_fills as route
    import backend.shared.helpers.settings as st
    monkeypatch.setattr(st, "get_string", lambda k, d="": '{"inserted": 2, "console": 9}')
    assert route._last_reconcile() == {"inserted": 2, "console": 9}
    monkeypatch.setattr(st, "get_string", lambda k, d="": "not json")
    assert route._last_reconcile() is None
    monkeypatch.setattr(st, "get_string", lambda k, d="": "")
    assert route._last_reconcile() is None


async def test_route_row_flags_derived_and_hides_context_unless_asked(factory, monkeypatch):
    import backend.api.routes.trade_fills as route
    from backend.api.models_trade_fills import TradeFill
    base = dict(broker="groww", account_key="ZG####", trade_id="O1:5", order_id="O1", exchange="NSE", symbol="X",
                product="CNC", side="BUY", quantity=5, price=10.0, filled_at=datetime(2026, 12, 18, 5, 0, tzinfo=timezone.utc),
                session_date=D, origin="broker-direct", quality="live", context={"v": 1})
    r = TradeFill(**base, source="derived_from_order")
    assert route.to_row(r).derived is True and route.to_row(r).context is None
    assert route.to_row(r, True).context == {"v": 1}
    assert route.to_row(TradeFill(**{**base, "trade_id": "T"}, source="poll")).derived is False


async def test_fuzzy_origin_respects_the_orders_remaining_quantity_budget(factory):
    aid = await _agent(factory, "expiry-close")
    ao = await _algo(factory, broker_order_id="K-ONE", agent_id=aid, quantity=15)
    await _console(factory, "T1", "XO1", qty="10.000000", when="2026-12-18T20:43:56")
    await _console(factory, "T2", "XO2", qty="10.000000", when="2026-12-18T20:44:56")   # 10 + 10 > 15: not this order
    await _run(factory)
    got = {f.trade_id: (f.origin, f.algo_order_id) for f in await _fills(factory)}
    assert got["T1"] == ("agent:expiry-close", ao) and got["T2"] == ("unknown", None)


async def test_fuzzy_origin_counts_fills_already_stored_for_the_order(factory):
    from backend.api.algo.trade_fills import insert_fills
    aid = await _agent(factory, "expiry-close")
    ao = await _algo(factory, broker_order_id="K-ONE", agent_id=aid, quantity=15)
    async with factory() as s:
        await insert_fills(s, [{"broker": "kite", "account_key": "ZG####", "trade_id": "P1", "order_id": "K-ONE",
                                "exchange": "MCX", "symbol": SYM, "product": "NRML", "side": "SELL", "quantity": 10,
                                "price": 1.0, "filled_at": datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc),
                                "session_date": D, "origin": "agent:expiry-close", "algo_order_id": ao,
                                "source": "poll", "quality": "live"}])
    await _console(factory, "T9", "XO9", qty="10.000000")
    await _run(factory)
    assert {f.trade_id: f.origin for f in await _fills(factory)}["T9"] == "unknown"


async def test_fuzzy_origin_window_is_short(factory):
    aid = await _agent(factory, "expiry-close")
    await _algo(factory, broker_order_id="K-ONE", agent_id=aid,
                created_at=datetime(2026, 12, 18, 11, 0, tzinfo=timezone.utc))        # 4 h before the 15:13 UTC fill
    await _console(factory, "T1", "XO1")
    await _run(factory)
    assert (await _fills(factory))[0].origin == "unknown"


async def test_not_before_clamps_the_window_start(factory):
    await _console(factory, "T1", "XO1", day=date(2026, 12, 16), when="2026-12-16T20:00:00")
    await _console(factory, "T2", "XO2")
    from backend.api.algo.trade_fill_reconcile import reconcile_trade_fills
    async with factory() as s:
        st = await reconcile_trade_fills(D, days=3, session=s, not_before=D)
    assert st["from"] == "2026-12-18" and st["inserted"] == 1
    assert {f.trade_id for f in await _fills(factory)} == {"T2"}


async def test_scheduled_run_never_reaches_back_before_the_first_poll_session(factory, monkeypatch):
    from backend.api.algo.trade_fill_reconcile import SYNCED_THROUGH_KEY, reconcile_if_due
    _gates(monkeypatch, factory)
    await _console(factory, "OLD", "XO0", day=date(2026, 12, 16), when="2026-12-16T20:00:00")
    await _console(factory, "NEW", "XO1")
    await _set(factory, SYNCED_THROUGH_KEY, "2026-12-18")
    st = await reconcile_if_due()                       # no poll row at all -> only the newest session
    assert st["from"] == "2026-12-18" and {f.trade_id for f in await _fills(factory)} == {"NEW"}
    assert st["inserted"] == 1


async def test_pending_until_the_marker_is_reconciled(factory, monkeypatch):
    from backend.api.algo.trade_fill_reconcile import (
        DONE_THROUGH_KEY, SYNCED_THROUGH_KEY, reconcile_pending)
    _gates(monkeypatch, factory)
    assert await reconcile_pending() is False
    await _set(factory, SYNCED_THROUGH_KEY, "2026-12-18")
    assert await reconcile_pending() is True
    await _set(factory, DONE_THROUGH_KEY, "2026-12-18")
    assert await reconcile_pending() is False
