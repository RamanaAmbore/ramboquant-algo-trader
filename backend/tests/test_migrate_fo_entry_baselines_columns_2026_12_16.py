"""`_migrate_fo_entry_baselines_columns` — idempotent column adds for a DB that predates
trade_id / reconcile_key (dev, 2026-12-16). Statement-shape test, same convention as
test_migrate_agent_events_mode.py (Postgres-only DDL cannot run on the sqlite test DB)."""
import asyncio
import inspect

import backend.api.database as dbmod


class _Conn:
    def __init__(self):
        self.sql = []

    async def execute(self, stmt, *a, **k):
        self.sql.append(str(stmt))


def _run():
    c = _Conn()
    asyncio.run(dbmod._migrate_fo_entry_baselines_columns(c))
    return c.sql


def test_adds_both_columns_idempotently_and_relaxes_algo_order_id():
    sql = _run()
    joined = " | ".join(sql)
    assert "ADD COLUMN IF NOT EXISTS trade_id VARCHAR(64)" in joined
    assert "ADD COLUMN IF NOT EXISTS reconcile_key VARCHAR(160)" in joined
    assert "ALTER COLUMN algo_order_id DROP NOT NULL" in joined
    assert "CREATE UNIQUE INDEX IF NOT EXISTS uq_fo_entry_baselines_reconcile_key" in joined


def test_second_run_is_identical_statements():
    assert _run() == _run()


def test_init_db_runs_it_after_create_tables():
    src = inspect.getsource(dbmod)
    assert src.index("_migrate_create_tables(conn)") < src.index("await _migrate_fo_entry_baselines_columns(conn)")
