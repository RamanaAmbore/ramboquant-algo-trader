"""GAP-10 second half: nullable daily_book.prev_close_source ('settlement' | 'broker').
Replace rule: a stored value is replaced only by a 'settlement' incoming value and only when the
stored source is 'broker'; settlement is never replaced; a legacy NULL-source non-null value is
never replaced; NULL/0 values are filled. Real sqlite + the real _UPSERT_SQL."""
from __future__ import annotations

import asyncio
import inspect
from datetime import date, datetime, timezone

import pytest
import pytest_asyncio
from sqlalchemy import (Column, Date, DateTime, Integer, MetaData, Numeric, String, Table, Text,
                        UniqueConstraint, text)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


@pytest_asyncio.fixture
async def session():
    meta = MetaData()
    Table("daily_book", meta,
          Column("id", Integer, primary_key=True, autoincrement=True),
          Column("date", Date, nullable=False), Column("account", String(32), nullable=False),
          Column("segment", String(16), nullable=False), Column("kind", String(16), nullable=False),
          Column("symbol", String(64), nullable=False), Column("exchange", String(8)),
          Column("qty", Integer, default=0), Column("lots", Integer, default=1),
          Column("lot_size", Integer, default=1), Column("avg_cost", Numeric), Column("ltp", Numeric),
          Column("day_pnl", Numeric), Column("total_pnl", Numeric), Column("prev_close", Numeric),
          Column("prev_close_backup", Numeric), Column("prev_close_source", String(16)),
          Column("payload_json", Text), Column("captured_at", DateTime(timezone=True), nullable=False),
          UniqueConstraint("date", "account", "kind", "symbol"))
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as c:
        await c.run_sync(meta.create_all)
    async with async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)() as s:
        yield s
    await eng.dispose()


def _row(pc, src=None, **kw):
    r = {"date": date(2026, 12, 24), "account": "A1", "segment": "equity", "kind": "positions",
         "symbol": "X", "exchange": "NSE", "qty": 1, "lots": 1, "lot_size": 1, "avg_cost": 1.0,
         "ltp": 10.0, "day_pnl": 0.0, "total_pnl": 0.0, "previous_close": pc,
         "payload_json": "{}", "captured_at": datetime.now(timezone.utc)}
    if src is not None:
        r["prev_close_source"] = src
    r.update(kw)
    r["previous_close_backup"] = r["previous_close"]
    return r


async def _write(s, row):
    from backend.api.algo.daily_snapshot_upsert import _UPSERT_SQL, tag_prev_close_source
    tag_prev_close_source([row])
    await s.execute(_UPSERT_SQL, [row])
    await s.commit()


async def _get(s):
    r = (await s.execute(text("SELECT prev_close, prev_close_source FROM daily_book"))).one()
    return (float(r[0]) if r[0] is not None else None), r[1]


def test_tag_defaults():
    from backend.api.algo.daily_snapshot_upsert import tag_prev_close_source
    rows = [{"previous_close": 5.0}, {"previous_close": None}, {"previous_close": 5.0, "prev_close_source": "settlement"},
            {"previous_close": 5.0, "prev_close_source": "bogus"}]
    tag_prev_close_source(rows)
    assert [r["prev_close_source"] for r in rows] == ["broker", None, "settlement", "broker"]


@pytest.mark.asyncio
async def test_first_write_records_broker(session):
    await _write(session, _row(100.0))
    assert await _get(session) == (100.0, "broker")


@pytest.mark.asyncio
async def test_settlement_replaces_broker(session):
    await _write(session, _row(100.0))
    await _write(session, _row(98.0, "settlement"))
    assert await _get(session) == (98.0, "settlement")


@pytest.mark.asyncio
async def test_broker_never_replaces_broker_or_settlement(session):
    await _write(session, _row(100.0))
    await _write(session, _row(99.0))
    assert await _get(session) == (100.0, "broker")
    await _write(session, _row(98.0, "settlement"))
    await _write(session, _row(97.0))
    await _write(session, _row(96.0, "settlement"))
    assert await _get(session) == (98.0, "settlement")


@pytest.mark.asyncio
async def test_legacy_null_source_value_is_never_replaced(session):
    await session.execute(text(
        "INSERT INTO daily_book (date,account,segment,kind,symbol,qty,prev_close,captured_at) "
        "VALUES ('2026-12-24','A1','equity','positions','X',1,100,'2026-12-24 10:00:00')"))
    await session.commit()
    await _write(session, _row(98.0, "settlement"))
    assert await _get(session) == (100.0, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [None, 0])
async def test_null_or_zero_value_is_filled(session, stored):
    await session.execute(text(
        "INSERT INTO daily_book (date,account,segment,kind,symbol,qty,prev_close,captured_at) "
        "VALUES ('2026-12-24','A1','equity','positions','X',1,:p,'2026-12-24 10:00:00')"), {"p": stored})
    await session.commit()
    await _write(session, _row(98.0))
    assert await _get(session) == (98.0, "broker")


@pytest.mark.asyncio
async def test_empty_incoming_keeps_source(session):
    await _write(session, _row(100.0))
    await _write(session, _row(None))
    assert await _get(session) == (100.0, "broker")


@pytest.mark.asyncio
async def test_direct_sql_without_tag_is_safe(session):
    from backend.api.algo.daily_snapshot_upsert import _UPSERT_SQL
    await session.execute(_UPSERT_SQL, [_row(100.0)])
    await session.commit()
    assert await _get(session) == (100.0, None)


def test_model_column_nullable_and_migration_idempotent():
    from backend.api.models_ops import DailyBook
    assert DailyBook.__table__.c.prev_close_source.nullable is True

    class C:
        sql: list = []
        async def execute(self, stmt, *a, **k):
            self.sql.append(str(stmt))
    from backend.api.database_migrations_trade_fills import _migrate_daily_book_prev_close_source
    c = C(); c.sql = []
    asyncio.run(_migrate_daily_book_prev_close_source(c))
    assert c.sql == ["ALTER TABLE daily_book ADD COLUMN IF NOT EXISTS prev_close_source VARCHAR(16)"]
    import backend.api.database as dbmod
    src = inspect.getsource(dbmod)
    assert src.index("_migrate_create_tables(conn)") < src.index("await _migrate_daily_book_prev_close_source(conn)")


def test_fix_prev_close_sql_tags_source():
    import backend.api.algo.daily_snapshot as ds
    src = inspect.getsource(ds.fix_daily_book_prev_close)
    assert "prev_close_source = 'broker'" in src and "prev_close_source = {src_expr}" in src
    assert 'src_tag = "settlement"' in src and "last_completed_session" in src


class _FakeSession:
    calls: list = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, stmt, params=None):
        _FakeSession.calls.append((str(stmt), params or {}))

        class R:
            rowcount = 0
        return R()

    async def commit(self):
        pass


def test_fallback_tags_settlement_only_for_last_completed_session_batch():
    import backend.api.algo.daily_snapshot as ds
    from datetime import time
    from unittest.mock import patch
    from zoneinfo import ZoneInfo
    _FakeSession.calls = []
    now = datetime(2026, 12, 22, 9, 0, tzinfo=ZoneInfo("Asia/Kolkata"))  # Tuesday, new session
    with patch.object(ds, "async_session", lambda: _FakeSession()), \
         patch.object(ds._exchange_clock, "get_nse_open_time", lambda: time(8, 0)), \
         patch.object(ds._exchange_clock, "_is_market_day_today", lambda: True):
        asyncio.run(ds.fix_daily_book_prev_close(now_ist=now))
    sql, params = next((s, p) for s, p in _FakeSession.calls if "WITH prev_ref" in s)
    assert "date AS ref_date" in sql and "THEN 'settlement' ELSE 'broker'" in sql
    # Tuesday 22 Dec: the last completed session is Monday 21 Dec for both gates
    assert params["lcs_e"] == date(2026, 12, 21) and params["lcs_c"] == date(2026, 12, 21)


def test_overnight_mode_never_claims_settlement():
    import backend.api.algo.daily_snapshot as ds
    from datetime import time
    from unittest.mock import patch
    from zoneinfo import ZoneInfo
    _FakeSession.calls = []
    now = datetime(2026, 12, 22, 6, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    with patch.object(ds, "async_session", lambda: _FakeSession()), \
         patch.object(ds._exchange_clock, "get_nse_open_time", lambda: time(8, 0)), \
         patch.object(ds._exchange_clock, "_is_market_day_today", lambda: True):
        asyncio.run(ds.fix_daily_book_prev_close(now_ist=now))
    sql, params = next((s, p) for s, p in _FakeSession.calls if "WITH prev_ref" in s)
    assert "prev_close_source = 'broker'" in sql and "lcs_e" not in params


def test_upsert_bind_is_typed_for_postgres():
    from backend.api.algo.daily_snapshot_upsert import _UPSERT_SQL
    assert str(_UPSERT_SQL._bindparams["prev_close_source"].type).startswith("VARCHAR")
