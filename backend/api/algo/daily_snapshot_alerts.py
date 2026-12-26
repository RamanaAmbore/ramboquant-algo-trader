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
        if snapshot_mid_session(r.get("exchange") or "NFO", market_open):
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
