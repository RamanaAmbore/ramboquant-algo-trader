"""trade_fills schema migrations (kept out of database_migrations.py for the size ratchet)."""
from __future__ import annotations


async def _migrate_trade_fills_exchange_order_id(conn) -> None:
    """GAP-42: add nullable `exchange_order_id` to trade_fills. Idempotent, additive, no
    backfill, no index (existing rows stay NULL). Rollback: DROP COLUMN."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE trade_fills ADD COLUMN IF NOT EXISTS exchange_order_id VARCHAR(64)"
    ))


async def _migrate_daily_book_prev_close_source(conn) -> None:
    """GAP-10: add nullable `prev_close_source` ('settlement' | 'broker') to daily_book.
    Idempotent, additive, no backfill (legacy rows stay NULL). Rollback: DROP COLUMN."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE daily_book ADD COLUMN IF NOT EXISTS prev_close_source VARCHAR(16)"
    ))
