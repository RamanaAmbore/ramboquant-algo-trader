"""Restart-time restore of the per-gate EOD snapshot sentinels (GAP-11, GAP-76, #25).

`_preload_snapshot_sentinels` seeds `_snapshot_fired_today` from `daily_book`.
Its old SQL had two defects, both fixed here in the conditions it aggregates:

* GAP-11: the NON-MCX sentinel was satisfied by ANY holdings row or non-MCX
  positions row in the 08:00-to-08:00 window, including a mid-session write, so
  a restart after the day's real close skipped the 15:45 EOD. It now needs a row
  captured at or after the session's NSE close.
* GAP-76: the MCX sentinel needed an MCX POSITION row, so a day with no MCX
  positions never seeded it and every restart between MCX close and 08:00 re-ran
  a full live snapshot over the final rows. A holdings/positions row captured at
  or after the MCX close (the post-close batch always writes every kind) now
  satisfies it. That is a schedule-derived proxy for "the post-MCX-close batch
  ran"; it is not a per-exchange confirmation.

An unresolvable boundary (cold schedule cache) falls back to the prior broad
condition for that gate, never to "not done".
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional


def nse_eod_close_boundary_ist(sess_date: date) -> Optional[datetime]:
    """Absolute IST close instant of the NON-MCX (equity) gate for *sess_date*."""
    from backend.api.helpers import exchange_clock
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE
    try:
        rows = exchange_clock._effective_gate_rows_for_date("NON-MCX", sess_date)
    except Exception:  # cold schedule cache: caller keeps the broad condition
        return None
    for row in rows:
        if row.close_time is not None:
            return datetime.combine(sess_date, row.close_time, tzinfo=INDIAN_TIMEZONE)
    return None


def sentinel_conditions(
    mcx_boundary: Optional[datetime], nse_boundary: Optional[datetime],
    session_start, session_end,
) -> "tuple[str, str, dict]":
    """(NON-MCX condition, MCX condition, bind params) for the sentinel query.

    Both conditions are portable SQL over `daily_book` columns so the caller
    can aggregate them with `bool_or` and tests can run them on SQLite.
    """
    params: dict = {"session_start": session_start, "session_end": session_end}
    non_mcx = "(kind = 'holdings' OR (kind = 'positions' AND exchange != 'MCX'))"
    if nse_boundary is not None:  # GAP-11: a close-or-later write, never intraday
        non_mcx += " AND captured_at >= :nse_close_boundary"
        params["nse_close_boundary"] = nse_boundary
    if mcx_boundary is not None:
        mcx = ("(kind = 'positions' AND exchange = 'MCX' AND ltp > 0 "
               "AND captured_at >= :mcx_close_boundary) "
               # GAP-76: any post-MCX-close batch row, so a day with no MCX
               # positions still seeds the sentinel.
               "OR (kind IN ('holdings', 'positions') AND captured_at >= :mcx_close_boundary)")
        params["mcx_close_boundary"] = mcx_boundary
    else:  # cold DST resolver: prior broad condition, never lose coverage
        mcx = "kind = 'positions' AND exchange = 'MCX'"
    return non_mcx, mcx, params
