"""Small pure helpers for the daily_book snapshot: account filter, broadcast, sparkline bar conversion.

Extracted verbatim from backend/api/algo/daily_snapshot.py (no behaviour change);
the facade re-exports every name below.
"""

from datetime import date
import json
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.algo.daily_snapshot")


def _snap_all_filtered(
    account: str, target_date: date, raw: dict, h_rows: list, p_rows: list
) -> bool:
    """Return True when the broker returned data but every row was filtered.

    Emits a warning and returns True (caller skips upsert) — the prior snapshot
    is preserved automatically because _upsert_rows([]) is a no-op.
    """
    raw_h_count = len(raw["holdings"])
    raw_p_count = len(raw["positions"] or [])
    if raw_h_count > 0 and len(h_rows) == 0:
        logger.warning(
            f"Snapshot [{account}] date={target_date} — ALL "
            f"{raw_h_count} holdings rows filtered (bad payload / zero ltp). "
            f"Prior snapshot preserved. No upsert performed."
        )
        return True
    if raw_p_count > 0 and len(p_rows) == 0:
        logger.warning(
            f"Snapshot [{account}] date={target_date} — ALL "
            f"{raw_p_count} positions rows filtered. "
            f"Prior snapshot preserved. No upsert performed."
        )
        return True
    return False

def _snap_broadcast_book_changed(accounts: list[str]) -> None:
    """Fan out a `book_changed` WS event after `snapshot_daily_book()`
    has committed at least one real daily_book row for *accounts*.

    `snapshot_daily_book()` is the function every closed-hours FULL
    daily_book writer (holdings/positions/trades/funds from a broker
    fetch) already calls through — the operator re-enable refresh via
    `brokers.py:_snapshot_books_if_closed`, the 08:00 daily reset, the
    23:45 MCX settlement write, and the admin `trigger_pnl_snapshot`
    route — so broadcasting here means every current AND future caller
    of THIS function gets it for free, with no per-caller wiring ever
    needed again.

    It is NOT the only writer of the `daily_book` table. Two other
    paths write directly via SQL and intentionally do NOT broadcast
    here, by scope: `fix_daily_book_prev_close()` (this module) issues
    its own `UPDATE daily_book` for the prev_close/ltp/day_pnl repair
    pass (called from `background.py`'s 08:00 IST transition and the
    overnight catch-up tick) — a dedicated SQL-level writer, not a
    caller of this function; and `routes/history.py:_hist_upsert_entry`
    (the admin-operator-triggered `/funds/backfill` endpoint) writes
    historical `kind='funds'` rows directly, a one-shot manual backfill
    rather than a live-state change. Neither is in scope for this fix —
    see CLAUDE.md's Scope Discipline note. A `daily_book` row changed
    by either path will NOT fan out a `book_changed` event.

    Mirrors the exact `book_changed` event shape
    `backend/api/routes/orders.py:_postback_broadcast_fanout` already
    emits on every terminal order status, which `frontend/src/lib/data/
    bookChanged.js`'s existing singleton subscriber already listens for
    — every current consumer (`PositionStrip.svelte`, `PerformancePage.
    svelte`, `MarketPulse.svelte`, `portfolioStore.svelte.js`,
    `orderFillDetector.js`) only reacts to the monotonic counter bump,
    never branches on `reason`, so a new reason string here is safe.

    `account` carries every masked account code that actually wrote a
    row this call, comma-joined — a whole-books snapshot isn't scoped
    to one symbol the way a postback is, so `exchange`/`tradingsymbol`
    are left blank. `reason="books_refreshed"` is deliberately distinct
    from a postback's own terminal-order-status reason vocabulary
    (COMPLETE/CANCELLED/REJECTED/EXPIRED).

    Best-effort only, same precedent as `_postback_broadcast_fanout`'s
    own outer try/except: a broadcast failure must NEVER affect or roll
    back the snapshot write, which has already committed by the time
    this runs. `broadcast()` is imported lazily to match the existing
    algo/background-layer → routes/ws.py calling convention (see
    `background.py:_task_performance`, `orders_postback.py`).
    """
    try:
        import time as _time
        from backend.api.routes.ws import broadcast as _broadcast
        joined = ",".join(a for a in accounts if a)
        _broadcast(json.dumps({
            "event": "book_changed",
            "account": joined, "exchange": "",
            "tradingsymbol": "", "reason": "books_refreshed",
            "ts": int(_time.time() * 1000),
        }))
    except Exception as e:
        logger.warning(f"snapshot_daily_book: book_changed broadcast failed: {e}")


def _snap_bars_to_points(bars: list) -> list[dict]:
    """Convert raw OHLCV bar dicts to ``[{"t": date_str, "ltp": float}]``.

    Skips bars that are not dicts or that lack ``date`` / ``close`` fields.
    Returns an empty list when ``bars`` is empty or fully malformed.
    """
    points: list[dict] = []
    for b in bars:
        try:
            d = b.get("date") if isinstance(b, dict) else None
            c = b.get("close") if isinstance(b, dict) else None
            if d is None or c is None:
                continue
            points.append({"t": str(d), "ltp": float(c)})
        except Exception:
            continue
    return points


async def session_series(points: list, symbol: str, exchange: str, now,
                         target_date: date) -> "list | None":
    """`points` ending at the symbol's session (its newest completed one, never later than
    `target_date`). Daily bars seldom hold that day yet, so the missing end is the stored
    price of the session; None (write nothing) when there is none. An unknown calendar or
    an undated bar passes unchanged."""
    from backend.api.algo import price_session as ps
    from backend.api.persistence import price_snapshot_store as store
    market = ps.market_of(exchange)
    session = market and await ps.last_session(market, now)
    newest = str((points[-1] or {}).get("t") or "")[:10]
    if not (session and newest):
        return points
    session = min(session, target_date)
    if newest >= session.isoformat():
        return points
    price = await store.price_of(exchange, symbol, session)
    if price:
        return [*points, {"t": session.isoformat(), "ltp": price}]
    logger.info(f"sparkline {exchange}:{symbol}: no price of {session} yet, not written")
    return None
