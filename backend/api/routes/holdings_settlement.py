"""Prior-session settlement LTP for the closed-hours holdings Day P&L (#172)."""
from backend.api.helpers.snapshot_sql import latest_batch_cte as _latest_batch_cte
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.session_anchor import session_anchor_sql

logger = get_logger(__name__)


def _settle_batch_cte() -> str:
    """`settle_batch`: per (account, symbol), the stored LTP of the session before
    the one `latest_batch` was captured in (08:00 IST anchor of that batch), 7-day
    lookback. This is the closed-hours Day P&L reference (CLAUDE.md "Critical math
    guards"); `daily_book.prev_close` is the broker's close (#172)."""
    anchor = session_anchor_sql("lb.max_at")
    return f"""settle_batch AS (
        SELECT DISTINCT ON (db.account, db.symbol)
               db.account, db.symbol, db.ltp AS settle_ltp,
               db.captured_at AS settle_at
        FROM daily_book db
        JOIN latest_batch lb
          ON db.account = lb.account
        WHERE db.kind = 'holdings'
          AND db.ltp IS NOT NULL AND db.ltp > 0
          AND db.captured_at < {anchor}
          AND db.captured_at >= {anchor} - INTERVAL '7 days'
        ORDER BY db.account, db.symbol, db.captured_at DESC
    )"""


async def _snapshot_settlement_map() -> "dict[tuple[str, str], float]":
    """(account, symbol) -> settlement LTP of the session before the newest holdings
    batch (the batch `latest_snapshot_ltp_map("holdings")` reads). {} on failure."""
    from backend.api.database import async_session
    from sqlalchemy import text as _sql_text
    sql = f"""
        WITH {_latest_batch_cte(kind_sql="= 'holdings'")},
        {_settle_batch_cte()}
        SELECT account, symbol, settle_ltp FROM settle_batch
    """
    try:
        async with async_session() as session:
            result = await session.execute(_sql_text(sql))
            return {(str(a), str(s)): float(v) for a, s, v in result.all()}
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"holdings settlement lookup failed: {exc}")
        return {}
