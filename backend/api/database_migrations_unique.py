"""Explicit unique-index migration for the snapshot / NAV tables (GAP-24, #25).

`create_all` only creates the unique constraints when it creates the TABLE. A
table that pre-dates its constraint would make every `ON CONFLICT` upsert
raise. For each spec this adds the unique index when no unique index on the
same column set exists. NON-DESTRUCTIVE: if duplicate rows already exist the
index is NOT created, a CRITICAL is logged and no row is touched (resolving
the duplicates is an operator decision).
"""
from __future__ import annotations

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

UNIQUE_SPECS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("daily_book", ("date", "account", "kind", "symbol"), "uq_daily_book_day_acct_kind_sym"),
    ("trade_fills", ("broker", "account_key", "trade_id"), "uq_trade_fills_broker_acct_trade"),
    ("nav_daily", ("as_of_date",), "uq_nav_daily_as_of_date"),
    ("strategy_snapshots", ("strategy_id", "as_of_date"), "uq_strategy_snap_pair"),
    ("movers_snapshots", ("date",), "uq_movers_snapshots_date"),
    ("order_book_snapshots", ("kind", "date"), "uq_order_book_snapshots_kind_date"),
)

_EXISTING_SQL = """
    SELECT array_agg(a.attname::text ORDER BY a.attname) AS cols
    FROM pg_index i
    JOIN pg_class c ON c.oid = i.indrelid
    JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = ANY(i.indkey)
    WHERE c.relname = :t AND i.indisunique AND i.indpred IS NULL
    GROUP BY i.indexrelid
"""


def decide(cols: tuple[str, ...], existing: "list[list[str]]", has_duplicates: bool) -> str:
    """'present' | 'duplicates' | 'create' (pure; the DB reads feed it)."""
    want = sorted(cols)
    if any(sorted(e) == want for e in existing):
        return "present"
    return "duplicates" if has_duplicates else "create"


async def _migrate_unique_indexes(conn) -> None:
    from sqlalchemy import text
    for table, cols, name in UNIQUE_SPECS:
        try:
            async with conn.begin_nested():
                rows = (await conn.execute(text(_EXISTING_SQL), {"t": table})).fetchall()
                existing = [list(r[0]) for r in rows if r[0]]
                if not existing and not (await conn.execute(
                        text("SELECT to_regclass(:t)"), {"t": table})).scalar():
                    continue                       # table absent (fresh DB handled by create_all)
                col_sql = ", ".join(cols)
                dup = (await conn.execute(text(
                    f"SELECT 1 FROM {table} GROUP BY {col_sql} HAVING COUNT(*) > 1 LIMIT 1"
                ))).first() is not None
                verdict = decide(cols, existing, dup)
                if verdict == "duplicates":
                    logger.critical(
                        "init_db: %s has duplicate rows on (%s); unique index %s NOT created "
                        "(no data changed, operator must resolve)", table, col_sql, name)
                elif verdict == "create":
                    await conn.execute(text(
                        f"CREATE UNIQUE INDEX IF NOT EXISTS {name} ON {table} ({col_sql})"))
                    logger.warning("init_db: created missing unique index %s on %s", name, table)
        except Exception as err:
            logger.warning("init_db: unique-index check skipped for %s — %s", table, err)
