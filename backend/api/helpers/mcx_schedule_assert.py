"""Daily assertion on the MCX default `exchange_schedule` row (GAP-28, #25).

The row is synced to the DST-resolved close only when `source='system'`; an
operator-edited row or a failed sync can leave a stale 23:30 close in winter,
so the settlement snapshot fires before the real close and stores mid-session
prices as EOD. This checks, once a day, that the row's close is not earlier
than the resolved close and that its snapshot time is at or after that close.
It only logs; it never edits the row.
"""
from __future__ import annotations

from datetime import time

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


def _mins(t: time) -> int:
    return t.hour * 60 + t.minute


def mcx_row_problem(row_close, row_snapshot, expected_close: time) -> "str | None":
    """Pure check. Clock arithmetic is circular (a 00:10 snapshot follows a
    23:55 close); a snapshot more than 6h after the close is read as BEFORE it."""
    if row_close is None:
        return "MCX default row has no close_time"
    if _mins(row_close) < _mins(expected_close):
        return (f"MCX row close {row_close:%H:%M} is earlier than the resolved close "
                f"{expected_close:%H:%M}; the snapshot would fire before the real close")
    if row_snapshot is not None:
        gap = (_mins(row_snapshot) - _mins(expected_close)) % 1440
        if gap > 360:
            return (f"MCX snapshot {row_snapshot:%H:%M} is before the resolved close "
                    f"{expected_close:%H:%M}")
    return None


def check_mcx_schedule_row(today=None) -> "str | None":
    """Read the cached default MCX row and log a warning on a problem."""
    try:
        from backend.api.algo.derivatives import mcx_non_agri_close_time
        from backend.api.helpers.exchange_clock import (
            _effective_gate_rows_for_date, _effective_snapshot_time,
        )
        from backend.shared.helpers.date_time_utils import timestamp_indian
        today = today or timestamp_indian().date()
        rows = [r for r in _effective_gate_rows_for_date("MCX", today)
                if r.date is None and r.session_name == "regular"]
        if not rows:
            return None
        row = rows[0]
        problem = mcx_row_problem(row.close_time, _effective_snapshot_time(row),
                                  mcx_non_agri_close_time(today))
        if problem:
            from backend.api.helpers.calendar_alert import emit_calendar_alert
            emit_calendar_alert("mcx_schedule_mismatch", "MCX schedule row mismatch",
                                f"{problem} (source={getattr(row, 'source', '?')})", "MCX schedule")
        return problem
    except Exception as e:
        logger.debug("mcx schedule assert skipped: %s", e)
        return None
