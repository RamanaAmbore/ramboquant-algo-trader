"""Idempotent DDL for `market_cycle_runs` beyond what create_all builds."""
from sqlalchemy import text

_STATEMENTS = (
    "ALTER TABLE market_cycle_runs ADD COLUMN IF NOT EXISTS resume_at TIMESTAMPTZ",
    "ALTER TABLE market_cycle_runs ADD COLUMN IF NOT EXISTS interruptions INTEGER NOT NULL DEFAULT 0",
    "CREATE INDEX IF NOT EXISTS ix_mcr_open ON market_cycle_runs (cycle_date, status) "
    "WHERE status IN ('pending','waiting','running','not_applicable','blocked')",
    "CREATE INDEX IF NOT EXISTS ix_mcr_bucket ON market_cycle_runs (cycle_date DESC, bucket)",
)


async def _migrate_market_cycle_runs(conn) -> None:
    for stmt in _STATEMENTS:
        await conn.execute(text(stmt))
