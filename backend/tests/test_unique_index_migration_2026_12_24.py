"""GAP-24: explicit, non-destructive unique-index migration."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

from backend.api import database_migrations_unique as m


def test_decide():
    cols = ("date", "account")
    assert m.decide(cols, [["account", "date"]], False) == "present"
    assert m.decide(cols, [["date"]], False) == "create"
    assert m.decide(cols, [], True) == "duplicates"


def test_specs_match_model_constraints():
    from backend.api.models_ops import DailyBook
    from backend.api.models_trade_fills import TradeFill  # noqa: F401
    names = {n for _, _, n in m.UNIQUE_SPECS}
    assert "uq_daily_book_day_acct_kind_sym" in names
    dbk = next(c for c in DailyBook.__table__.constraints if c.name == "uq_daily_book_day_acct_kind_sym")
    spec = next(c for t, c, n in m.UNIQUE_SPECS if t == "daily_book")
    assert sorted(spec) == sorted(col.name for col in dbk.columns)


def _conn(existing, dup, regclass="x"):
    calls = []

    async def execute(stmt, params=None):
        sql = str(stmt)
        calls.append(sql)
        r = MagicMock()
        if "pg_index" in sql:
            r.fetchall.return_value = existing
        elif "to_regclass" in sql:
            r.scalar.return_value = regclass
        elif "HAVING" in sql:
            r.first.return_value = (1,) if dup else None
        return r
    conn = MagicMock()
    conn.execute = execute
    nested = MagicMock()
    nested.__aenter__ = AsyncMock(return_value=None)
    nested.__aexit__ = AsyncMock(return_value=False)
    conn.begin_nested = lambda: nested
    return conn, calls


def test_creates_missing_index_only_without_duplicates():
    conn, calls = _conn([], False)
    asyncio.run(m._migrate_unique_indexes(conn))
    assert any("CREATE UNIQUE INDEX IF NOT EXISTS uq_daily_book" in c for c in calls)
    conn, calls = _conn([], True)
    asyncio.run(m._migrate_unique_indexes(conn))
    assert not any("CREATE UNIQUE" in c for c in calls)        # duplicates: nothing changed


def test_skips_when_present_or_table_absent():
    conn, calls = _conn([(["x"],)], False)
    conn2, calls2 = _conn([], False, regclass=None)
    asyncio.run(m._migrate_unique_indexes(conn2))
    assert not any("CREATE UNIQUE" in c for c in calls2)


def test_wired_into_init_db():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "api/database.py").read_text()
    assert "await _migrate_unique_indexes(conn)" in src
