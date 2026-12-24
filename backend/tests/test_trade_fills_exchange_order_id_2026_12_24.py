"""GAP-42: `trade_fills.exchange_order_id` (nullable) -- column, idempotent migration,
population from the broker trade payload, and `_exchange_order_map` served from it.
Real sqlite DB + real models; no broker mocks."""
from __future__ import annotations

import asyncio
import inspect
import json
from datetime import date, datetime, timezone

import pytest
import pytest_asyncio
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

RAW = "ZG0790"
D = date(2026, 12, 18)
SYM = "GOLDM26DEC125000CE"


@compiles(JSONB, "sqlite")
def _jsonb_sqlite(t, c, **k):
    return "JSON"


@compiles(ARRAY, "sqlite")
def _array_sqlite(t, c, **k):
    return "JSON"


# ---- step 1: column + migration ------------------------------------------------------

def test_model_has_nullable_exchange_order_id_and_no_new_index():
    from backend.api.models_trade_fills import TradeFill
    col = TradeFill.__table__.c.exchange_order_id
    assert col.nullable is True
    assert not any("exchange_order_id" in [c.name for c in i.columns] for i in TradeFill.__table__.indexes)
    assert {c.name for c in next(c for c in TradeFill.__table__.constraints
                                 if c.name == "uq_trade_fills_broker_acct_trade").columns} == {"broker", "account_key", "trade_id"}


class _Conn:
    def __init__(self):
        self.sql = []

    async def execute(self, stmt, *a, **k):
        self.sql.append(str(stmt))


def _run():
    from backend.api.database_migrations_trade_fills import _migrate_trade_fills_exchange_order_id
    c = _Conn()
    asyncio.run(_migrate_trade_fills_exchange_order_id(c))
    return c.sql


def test_migration_is_idempotent_add_column_only():
    sql = _run()
    assert sql == ["ALTER TABLE trade_fills ADD COLUMN IF NOT EXISTS exchange_order_id VARCHAR(64)"]
    assert _run() == sql


def test_init_db_runs_migration_after_create_tables():
    import backend.api.database as dbmod
    src = inspect.getsource(dbmod)
    assert src.index("_migrate_create_tables(conn)") < src.index("await _migrate_trade_fills_exchange_order_id(conn)")


# ---- step 2: population ----------------------------------------------------------------

def _kite(**kw):
    base = {"trade_id": "T1", "order_id": "K1", "exchange_order_id": "X1", "tradingsymbol": SYM,
            "exchange": "MCX", "transaction_type": "SELL", "quantity": 10, "average_price": 100.0,
            "product": "NRML", "fill_timestamp": "2026-12-18 20:00:00"}
    return {**base, **kw}


def test_normalise_fill_kite_carries_exchange_order_id():
    from backend.api.algo.trade_fills import normalise_fill
    f = normalise_fill("kite", _kite(), datetime(2026, 12, 18, 15, 0, 5, tzinfo=timezone.utc))
    assert f["exchange_order_id"] == "X1"


def test_normalise_fill_missing_is_none_never_invented():
    from backend.api.algo.trade_fills import normalise_fill
    row = _kite()
    row.pop("exchange_order_id")
    f = normalise_fill("kite", row, datetime(2026, 12, 18, 15, 0, 5, tzinfo=timezone.utc))
    assert f["exchange_order_id"] is None
    f = normalise_fill("kite", _kite(exchange_order_id=""), datetime(2026, 12, 18, 15, 0, 5, tzinfo=timezone.utc))
    assert f["exchange_order_id"] is None


def test_normalise_fill_dhan_reads_raw_exchange_order_id_else_none():
    from backend.api.algo.trade_fills import normalise_fill
    now = datetime(2026, 12, 18, 15, 0, 5, tzinfo=timezone.utc)
    base = _kite()
    base.pop("exchange_order_id")
    f = normalise_fill("dhan", {**base, "_raw": {"exchangeOrderId": "DX9"}}, now)
    assert f["exchange_order_id"] == "DX9"
    assert normalise_fill("dhan", {**base, "_raw": {}}, now)["exchange_order_id"] is None


def test_console_fill_stores_exchange_order_id():
    from types import SimpleNamespace
    from backend.api.algo.trade_fill_reconcile import _console_fill
    raw = {"quantity": "10", "price": "100", "trade_type": "sell", "order_execution_time": "2026-12-18T20:43:56"}
    row = SimpleNamespace(raw_row=raw, trade_id="T9", order_id="X9", symbol=SYM, exchange="MCX")
    assert _console_fill(row, {"X9": "K9"})["exchange_order_id"] == "X9"
    assert _console_fill(row, {})["exchange_order_id"] == "X9"
    row2 = SimpleNamespace(raw_row=raw, trade_id="T9", order_id="", symbol=SYM, exchange="MCX")
    assert _console_fill(row2, {})["exchange_order_id"] is None


# ---- step 3: _exchange_order_map ---------------------------------------------------------

@pytest_asyncio.fixture
async def factory():
    import backend.api.models  # noqa: F401
    import backend.api.models_trade_fills  # noqa: F401
    from backend.api.database import Base
    from backend.shared.helpers.utils import register_accounts
    register_accounts([RAW, "ZJ6294"])
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as c:
        await c.run_sync(lambda sc: Base.metadata.create_all(
            sc, tables=[Base.metadata.tables[n] for n in ("trade_fills", "daily_book")]))
    yield async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    await eng.dispose()


async def _fill(s, tid, oid, xo, account=None, day=D):
    from backend.api.models_trade_fills import TradeFill
    from backend.shared.helpers.utils import mask_account
    s.add(TradeFill(broker="kite", account_key=account or mask_account(RAW), trade_id=tid, order_id=oid,
                    exchange="MCX", symbol=SYM, side="SELL", quantity=1, price=1,
                    filled_at=datetime(2026, 12, 18, 12, tzinfo=timezone.utc), session_date=day,
                    exchange_order_id=xo))
    await s.commit()


async def _book(s, tid, xo, oid):
    from backend.api.models import DailyBook
    from backend.shared.helpers.utils import mask_account
    s.add(DailyBook(date=D, account=mask_account(RAW), kind="trades", segment="commodities", symbol=f"{SYM}#{tid}",
                    payload_json=json.dumps({"trade_id": tid, "exchange_order_id": xo, "order_id": oid})))
    await s.commit()


@pytest.mark.asyncio
async def test_map_served_from_trade_fills_and_falls_back_to_daily_book(factory):
    from backend.api.algo.trade_fill_reconcile import _exchange_order_map
    async with factory() as s:
        await _fill(s, "T1", "K1", "X1")          # new row: id present
        await _fill(s, "T2", "K2", None)          # NULL row: ignored
        await _book(s, "T3", "X3", "K3")          # older row: daily_book only
        await _book(s, "T1", "X1", "KOLD")        # conflict: trade_fills wins
        m = await _exchange_order_map(s, RAW, D, D)
    assert m == {"X1": "K1", "X3": "K3"}


@pytest.mark.asyncio
async def test_map_ignores_reconcile_rows_whose_order_id_is_the_exchange_id(factory):
    from backend.api.algo.trade_fill_reconcile import _exchange_order_map
    async with factory() as s:
        await _fill(s, "T1", "X1", "X1")          # unmapped reconcile row: order_id == exchange id
        m = await _exchange_order_map(s, RAW, D, D)
    assert m == {}


@pytest.mark.asyncio
async def test_map_scoped_to_account_and_dates(factory):
    from backend.api.algo.trade_fill_reconcile import _exchange_order_map
    from backend.shared.helpers.utils import mask_account
    async with factory() as s:
        await _fill(s, "T1", "K1", "X1", account=mask_account("ZJ6294"))
        await _fill(s, "T2", "K2", "X2", day=date(2026, 12, 1))
        assert await _exchange_order_map(s, RAW, D, D) == {}
