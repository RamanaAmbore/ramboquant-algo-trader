"""End-of-day snapshot health alerts (#109 item 5).

An EOD snapshot that writes zero positions rows for an account that still
holds open positions leaves the next session without a Day P&L baseline.
`snapshot_daily_book` already logs a warning in that case; this adds one
operator alert per account per session date (masked account id).
"""
from __future__ import annotations

import asyncio
from datetime import date

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.exchanges import exch_or_default

logger = get_logger(__name__)

_ALERTED: set[tuple[str, str]] = set()


def held_positions_unwritten(raw_positions, p_rows, market_open: bool) -> int:
    """Count open broker positions that an EOD snapshot should have written
    but did not (no position rows at all). Mid-session rows are excluded:
    those are skipped on purpose."""
    if p_rows:
        return 0
    from backend.api.helpers.segment_cfg import snapshot_mid_session
    n = 0
    for r in raw_positions or []:
        if not r.get("tradingsymbol"):
            continue
        try:
            if not float(r.get("quantity") or 0):
                continue
        except (TypeError, ValueError):
            continue
        if snapshot_mid_session(exch_or_default(r.get("exchange")), market_open):
            continue
        n += 1
    return n


async def alert_zero_row_snapshot(account: str, target_date: date, raw: dict,
                                  p_rows, market_open: bool) -> bool:
    """Send one alert per (account, date) when a held-positions snapshot wrote
    nothing. Returns True when an alert was sent now."""
    n = held_positions_unwritten(raw.get("positions"), p_rows, market_open)
    key = (account, str(target_date))
    if not n or key in _ALERTED:
        return False
    _ALERTED.add(key)
    try:
        from backend.shared.helpers.utils import mask_account
        from backend.shared.helpers.alert_utils import send_ntfy_alert
        who = mask_account(account)
        msg = (f"EOD snapshot for {who} on {target_date} wrote 0 positions rows "
               f"while the broker reports {n} open position(s). The next session's "
               f"Day P&L baseline for this account may be missing.")
        logger.warning(msg)
        await asyncio.to_thread(send_ntfy_alert, "Snapshot wrote zero rows", msg)
    except Exception as e:  # alerting must never break the snapshot
        logger.warning(f"zero-row snapshot alert failed: {e}")
    return True


# ---------------------------------------------------------------------------
# Settlement ltp gaps (#109 item 3)
# ---------------------------------------------------------------------------
# The next session's Day P&L reference is the settlement `daily_book.ltp` of
# the session that just closed (CLAUDE.md close_price/ltp invariant). A held
# row (qty != 0) whose ltp is NULL or <= 0 would leave that symbol without a
# reference. This is READ-ONLY: it neither writes rows nor changes any
# prev_close semantics.

_GAP_SQL = """
SELECT account, kind, symbol, exchange FROM daily_book
 WHERE date = :d AND kind IN ('positions', 'holdings') AND qty <> 0
   AND (ltp IS NULL OR ltp <= 0)
 ORDER BY account, kind, symbol
"""

_GAP_ALERTED: set[str] = set()


async def settlement_ltp_gaps(session_date: date) -> list[tuple[str, str, str]]:
    """(account, kind, symbol) of held rows lacking a settlement ltp."""
    from sqlalchemy import text
    from backend.api.database import async_session
    async with async_session() as s:
        res = await s.execute(text(_GAP_SQL), {"d": session_date})
        rows = res.fetchall()
    # An exchange still open (e.g. MCX at the NSE settle) legitimately has no
    # final ltp yet - only gaps on closed exchanges count.
    from backend.api.helpers.segment_cfg import snapshot_mid_session
    return [(r[0], r[1], r[2]) for r in rows
            if not snapshot_mid_session(exch_or_default(r[3]), True)]


async def alert_settlement_ltp_gaps(session_date: date) -> int:
    """Alert once per session date when held symbols lack a settlement ltp.
    Returns the number of gap rows found (0 when clean or on query error)."""
    try:
        gaps = await settlement_ltp_gaps(session_date)
    except Exception as e:
        logger.warning(f"settlement ltp gap check failed: {e}")
        return 0
    key = str(session_date)
    if not gaps or key in _GAP_ALERTED:
        return len(gaps)
    _GAP_ALERTED.add(key)
    try:
        from backend.shared.helpers.utils import mask_account
        from backend.shared.helpers.alert_utils import send_ntfy_alert
        per: dict[str, int] = {}
        for acct, _kind, _sym in gaps:
            per[mask_account(acct)] = per.get(mask_account(acct), 0) + 1
        detail = ", ".join(f"{a}: {n}" for a, n in sorted(per.items()))
        sample = ", ".join(sorted({g[2] for g in gaps})[:5])
        msg = (f"{len(gaps)} held row(s) have no settlement ltp for session "
               f"{session_date} ({detail}); e.g. {sample}. Next session's Day P&L "
               f"reference for these symbols falls back to the broker close.")
        logger.warning(msg)
        await asyncio.to_thread(send_ntfy_alert, "Settlement ltp gap", msg)
    except Exception as e:
        logger.warning(f"settlement ltp gap alert failed: {e}")
    return len(gaps)
