"""SQL of `price_snapshot` (#141). Two rules live in the statement, not in callers:
a NULL or zero price never replaces a stored one, and a settled price is replaced only by
a settled one."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Iterable

from sqlalchemy import bindparam, text

from backend.api.database import async_session
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

KEEP_DAYS = 30

_ENSURE = text("""
    INSERT INTO price_snapshot (exchange, symbol, session_date)
    VALUES (:exchange, :symbol, :session_date)
    ON CONFLICT (exchange, symbol, session_date) DO NOTHING
""")

_TAKE = ("(excluded.price IS NOT NULL AND excluded.price > 0 AND "
         "(price_snapshot.price IS NULL OR excluded.settled OR NOT price_snapshot.settled))")

_WRITE = text(f"""
    INSERT INTO price_snapshot
        (exchange, symbol, session_date, price, captured_at, settled, source)
    VALUES (:exchange, :symbol, :session_date, :price, :captured_at, :settled, :source)
    ON CONFLICT (exchange, symbol, session_date) DO UPDATE SET
        price = CASE WHEN {_TAKE} THEN excluded.price ELSE price_snapshot.price END,
        captured_at = CASE WHEN {_TAKE} THEN excluded.captured_at
                           ELSE price_snapshot.captured_at END,
        settled = CASE WHEN {_TAKE} THEN excluded.settled ELSE price_snapshot.settled END,
        source = CASE WHEN {_TAKE} THEN excluded.source ELSE price_snapshot.source END
""")


def _pairs(rows: Iterable) -> "set[tuple[str, str]]":
    return {(str(e).upper(), str(s).upper()) for e, s in rows}


async def ensure(pairs: "set[tuple[str, str]]", session_date: date) -> None:
    """Freeze the set: one unpriced row per (exchange, symbol) not stored yet."""
    if not pairs:
        return
    async with async_session() as s:
        await s.execute(_ENSURE, [{"exchange": e, "symbol": sym, "session_date": session_date}
                                  for e, sym in sorted(pairs)])
        await s.commit()


async def write(prices: "dict[tuple[str, str], float]", session_date: date, *,
                settled: bool, source: str = "quote") -> int:
    """Store the positive prices; returns how many were sent."""
    stamp = datetime.now(timezone.utc)
    rows = [{"exchange": e, "symbol": sym, "session_date": session_date, "price": float(p),
             "captured_at": stamp, "settled": settled, "source": source}
            for (e, sym), p in prices.items() if p and p > 0]
    if not rows:
        return 0
    async with async_session() as s:
        await s.execute(_WRITE, rows)
        await s.commit()
    return len(rows)


async def stored_set(session_date: date, exchanges: "tuple[str, ...]", *,
                     unpriced_only: bool = False,
                     unsettled_only: bool = False) -> "set[tuple[str, str]]":
    """(exchange, symbol) rows of the session on `exchanges`. `unsettled_only`: unpriced
    or priced before close+15."""
    q = ("SELECT exchange, symbol FROM price_snapshot "
         "WHERE session_date = :d AND exchange IN :x")
    if unpriced_only:
        q += " AND price IS NULL"
    if unsettled_only:
        q += " AND (price IS NULL OR NOT settled)"
    async with async_session() as s:
        result = await s.execute(text(q).bindparams(bindparam("x", expanding=True)),
                                 {"d": session_date, "x": list(exchanges)})
        return _pairs(result.all())


async def price_of(exchange: str, symbol: str, session_date: date) -> "float | None":
    async with async_session() as s:
        result = await s.execute(text(
            "SELECT price FROM price_snapshot WHERE exchange = :e AND symbol = :s "
            "AND session_date = :d AND price IS NOT NULL"),
            {"e": exchange.upper(), "s": symbol.upper(), "d": session_date})
        row = result.first()
    return float(row[0]) if row else None


async def recent_symbols(days: int = 4) -> "set[tuple[str, str]]":
    """(symbol, exchange) of the latest sessions' sets (sparkline universe)."""
    cutoff = timestamp_indian().date() - timedelta(days=days)
    async with async_session() as s:
        result = await s.execute(text(
            "SELECT DISTINCT symbol, exchange FROM price_snapshot WHERE session_date >= :d"),
            {"d": cutoff})
        return _pairs(result.all())


async def with_close_set(seen: set, cap: int) -> "list[tuple[str, str]]":
    """`seen` plus the close set (winners/losers, roots), capped. Book and watchlist come
    first: the cap never drops a held symbol for a close-set one."""
    extra: set = set()
    try:
        extra = await recent_symbols() - seen
    except Exception as e:
        logger.warning(f"sparkline universe: stored close set unreadable: {e}")
    return (sorted(seen) + sorted(extra))[:cap]


async def purge(session) -> int:
    """Retention: drop sessions older than `KEEP_DAYS` (caller commits)."""
    result = await session.execute(
        text("DELETE FROM price_snapshot WHERE session_date < :d"),
        {"d": timestamp_indian().date() - timedelta(days=KEEP_DAYS)})
    return max(result.rowcount or 0, 0)
