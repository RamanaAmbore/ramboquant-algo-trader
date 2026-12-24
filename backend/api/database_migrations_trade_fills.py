"""trade_fills schema migrations (kept out of database_migrations.py for the size ratchet)."""
from __future__ import annotations


async def _migrate_trade_fills_exchange_order_id(conn) -> None:
    """GAP-42: add nullable `exchange_order_id` to trade_fills. Idempotent, additive, no
    backfill, no index (existing rows stay NULL). Rollback: DROP COLUMN."""
    from sqlalchemy import text
    await conn.execute(text(
        "ALTER TABLE trade_fills ADD COLUMN IF NOT EXISTS exchange_order_id VARCHAR(64)"
    ))
