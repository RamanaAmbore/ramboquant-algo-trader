"""Target-date guard for the manual admin daily-book snapshot (GAP-08)."""
from __future__ import annotations

from datetime import date

from litestar.exceptions import HTTPException


def check_snapshot_target(target: date, today: date, is_trading_day=None) -> None:
    """Refuse a snapshot target that would corrupt `daily_book`.

    The snapshot always fetches TODAY's live book, so writing it under a past
    date plants today's rows (and prunes that date's real rows); a future date
    or a non-trading date writes a baseline no session reads and collapses the
    Day P&L baseline. Only an IST trading day equal to today is accepted."""
    if target > today:
        raise HTTPException(status_code=422, detail=f"Snapshot date {target} is in the future")
    if target < today:
        raise HTTPException(
            status_code=409,
            detail=f"Snapshot date {target} is in the past: the snapshot captures the live book "
                   "and would overwrite that day's rows with today's data. Repair a past date "
                   "with the documented SQL (docs/reference/market-hours-calendar.md).")
    if is_trading_day is None:
        from backend.api.helpers.exchange_clock import is_trading_day_today as is_trading_day
    if not is_trading_day(target):
        raise HTTPException(status_code=409, detail=f"{target} is not a trading day; no snapshot written")
