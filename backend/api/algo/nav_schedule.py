"""Session-dated trigger for the scheduled EOD NAV run (GAP-07, #25).

The run used to key everything on the CALENDAR date and clamp a post-midnight
MCX snapshot trigger (winter non-agri close 23:55 -> 00:10) to 23:59, which left
a one-minute window and no catch-up: a restart around the close lost the day or
misdated it. Everything is now keyed on the trading-SESSION date (the
`[08:00, next 08:00)` window, same convention as `session_date_of`), the trigger
is an absolute datetime that may fall after midnight, and the run keeps going
until the session rolls over at 08:00, so a late restart still writes the right
session's row.

All inputs are `date`/`time` pairs (`now.date()`, `now.time()`), no tzinfo, so
the functions stay pure.
"""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta
from typing import Callable, Optional

from backend.shared.helpers import market_times as _mt

SESSION_ROLLOVER = _mt.SESSION_RESET
# Last resort when no gate resolves: equity close + 30 min (16:00 on a normal day).
FALLBACK_OFFSET = timedelta(minutes=30)


def session_date(now_date: date, now_time: dtime) -> date:
    """Trading-session date for a wall-clock moment (before 08:00 = prior day)."""
    return now_date - timedelta(days=1) if now_time < SESSION_ROLLOVER else now_date  # same rule as session_anchor.session_date_of


def _row_target(sess: date, row) -> Optional[datetime]:
    from backend.api.helpers.exchange_clock import (
        _effective_snapshot_day_offset, _effective_snapshot_time,
    )
    t = _effective_snapshot_time(row)
    if t is None:
        return None
    return datetime.combine(sess + timedelta(days=_effective_snapshot_day_offset(row)), t)


def target_datetime(sess: date, mcx_rows: list, non_mcx_rows: list) -> datetime:
    """Absolute (naive IST) trigger: MCX settle moment, else NON-MCX's, else 16:00."""
    for rows in (mcx_rows, non_mcx_rows):
        t = _row_target(sess, rows[0]) if rows else None
        if t is not None:
            return t
    return datetime.combine(sess, _mt.NSE_CLOSE) + FALLBACK_OFFSET


def rows_for_session(gate: str, sess: date, today: date) -> list:
    from backend.api.helpers import exchange_clock as ec
    if sess == today:
        return ec._effective_gate_rows(gate)  # today-anchored seam
    return ec._effective_gate_rows_for_date(gate, sess)


def nav_run_plan(
    now_date: date, now_time: dtime, grace: timedelta,
    rows_fn: Callable[[str, date, date], list] = rows_for_session,
) -> "tuple[date, bool, bool]":
    """(session date, due, force). `force` is True once `grace` has passed the
    trigger, unclamped, so a post-midnight run keeps its protection window."""
    sess = session_date(now_date, now_time)
    target = target_datetime(
        sess, rows_fn("MCX", sess, now_date), rows_fn("NON-MCX", sess, now_date),
    )
    now_dt = datetime.combine(now_date, now_time)
    return sess, now_dt >= target, now_dt >= target + grace
