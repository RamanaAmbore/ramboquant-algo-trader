"""Prior-session settlement LTP for the closed-hours Day P&L of holdings and positions
(#172, #187)."""
from backend.api.helpers.session_bound import is_session_day, last_completed_session
from backend.api.helpers.settlement_peer import bound_snapshot_rows
from backend.api.helpers.snapshot_sql import latest_batch_cte as _latest_batch_cte
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.shared.helpers.session_anchor import session_anchor_sql, session_date_of

logger = get_logger(__name__)


def _settle_batch_cte(kind: str = "holdings") -> str:
    """`settle_batch`: per (account, symbol), the stored LTP of the session before
    the one `latest_batch` was captured in (08:00 IST anchor of that batch), 7-day
    lookback. This is the closed-hours Day P&L reference (CLAUDE.md "Critical math
    guards"); `daily_book.prev_close` is the broker's close (#172)."""
    anchor = session_anchor_sql("lb.max_at")
    # a flat positions row stores the exit price, not the settlement
    flat = "AND db.qty != 0" if kind == "positions" else ""
    return f"""settle_batch AS (
        SELECT DISTINCT ON (db.account, db.symbol)
               db.account, db.symbol, db.ltp AS settle_ltp,
               db.captured_at AS settle_at
        FROM daily_book db
        JOIN latest_batch lb
          ON db.account = lb.account
        WHERE db.kind = '{kind}' {flat}
          AND db.ltp IS NOT NULL AND db.ltp > 0
          AND db.captured_at < {anchor}
          AND db.captured_at >= {anchor} - INTERVAL '7 days'
        ORDER BY db.account, db.symbol, db.captured_at DESC
    )"""


def _batch_is_current(exchange: str, captured_at, now) -> bool:
    """False while the newest batch predates the session that just closed (e.g.
    between the NSE close and its settled write)."""
    today = session_date_of(now)
    need = today if is_session_day(exchange, today) else last_completed_session(exchange, now)
    return session_date_of(captured_at) >= need


async def _snapshot_settlement_map(
    kind: str = "holdings", stale: "set | None" = None, unowned: "set | None" = None,
) -> "dict[tuple[str, str], float]":
    """(account, symbol) -> settlement LTP of the session before the newest `kind`
    batch (the batch `latest_snapshot_ltp_map(kind)` reads). `stale` collects the
    keys whose batch is not of the current session, `unowned` those of an earlier
    session whose reference is not the account's own row. {} on failure."""
    from backend.api.database import async_session
    from sqlalchemy import text as _sql_text
    sql = f"""
        WITH {_latest_batch_cte(kind_sql=f"= '{kind}'")},
        {_settle_batch_cte(kind)}
        SELECT db.account, db.symbol, db.exchange, sb.settle_ltp, sb.settle_at, db.captured_at
        FROM daily_book db
        JOIN latest_batch lb
          ON db.account = lb.account AND db.captured_at = lb.max_at
        LEFT JOIN settle_batch sb
          ON db.account = sb.account AND db.symbol = sb.symbol
        WHERE db.kind = '{kind}' AND db.ltp IS NOT NULL AND db.ltp > 0
    """
    try:
        async with async_session() as session:
            rows = (await session.execute(_sql_text(sql))).all()
        own = {(r[0], r[1]): r[3] for r in rows}
        rows = await bound_snapshot_rows(rows, settle=3, settle_at=4, captured=5)
        if unowned is not None:
            today = session_date_of(timestamp_indian())
            unowned.update((str(r[0]), str(r[1])) for r in rows
                           if session_date_of(r[5]) < today
                           and (own[(r[0], r[1])] is None or own[(r[0], r[1])] != r[3]))
        if stale is not None:
            now = timestamp_indian()
            stale.update((str(r[0]), str(r[1])) for r in rows
                         if not _batch_is_current(str(r[2] or ""), r[5], now))
        return {(str(r[0]), str(r[1])): float(r[3]) for r in rows if r[3] is not None}
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"{kind} settlement lookup failed: {exc}")
        return {}
