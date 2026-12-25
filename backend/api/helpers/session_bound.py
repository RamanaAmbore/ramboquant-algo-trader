"""Recency bound for the prior-session close lookup (GAP-05 / OBS-03 / GAP-10).

The `daily_book.ltp` prev_close lookup is "latest batch before the cutoff"
with no lower bound, so a missing close batch silently reaches back to an
older session. Operator decision 2026-12-25: the candidate is still used
(never blanked) but, when its session is older than the exchange's last
COMPLETED trading session, the row is flagged `price_estimated` (the "*").
The close_price/ltp invariant is unchanged: `daily_book.ltp` stays canonical.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Mapping, Optional

import pandas as pd

from backend.shared.helpers.session_anchor import session_date_of

_MAX_WALKBACK = 10


def is_session_day(exchange: str, d: date) -> bool:
    """True when *exchange*'s gate trades on session date *d*.

    Calendar-driven (exchange_schedule cache incl. holidays). Fails open to a
    plain weekday test when the cache or the exchange's gate is unknown.
    """
    from backend.api.helpers import exchange_clock as ec
    gate = ec._exchange_to_gate(exchange) if ec._CACHE and exchange else None
    if gate is None:
        return d.weekday() < 5
    return any(r.open_time is not None for r in ec._effective_gate_rows_for_date(gate, d))


def last_completed_session(exchange: str, now: Optional[datetime] = None) -> date:
    """Latest trading session date strictly before the session *now* is in."""
    if now is None:
        from backend.shared.helpers.date_time_utils import timestamp_indian
        now = timestamp_indian()
    d = session_date_of(now) - timedelta(days=1)
    for _ in range(_MAX_WALKBACK):
        if is_session_day(exchange, d):
            return d
        d -= timedelta(days=1)
    return d


def stale_close_indices(raw: pd.DataFrame, ref_at: Mapping, now: Optional[datetime] = None,
                        only=None) -> list:
    """Row indices whose matched close batch (`ref_at[(account, symbol)]`, a
    `captured_at` datetime) predates the exchange's last completed session.
    `only` restricts the scan to those indices (the rows actually patched)."""
    out: list = []
    if raw.empty or not ref_at:
        return out
    bounds: dict[str, date] = {}
    has_ex = 'exchange' in raw.columns
    for idx in (raw.index if only is None else only):
        at = ref_at.get((str(raw.at[idx, 'account']), str(raw.at[idx, 'tradingsymbol'])))
        if not isinstance(at, datetime):
            continue
        ex = str(raw.at[idx, 'exchange']).upper() if has_ex else ""
        if ex not in bounds:
            bounds[ex] = last_completed_session(ex, now)
        if session_date_of(at) < bounds[ex]:
            out.append(idx)
    return out


def flag_stale_close(raw: pd.DataFrame, ref_at: Mapping, now: Optional[datetime] = None,
                     only=None) -> list:
    """Flag stale-batch rows `price_estimated`; returns the flagged indices."""
    idxs = stale_close_indices(raw, ref_at, now, only)
    if idxs:
        from backend.api.helpers.price_estimate import mark_estimated_frame
        mark_estimated_frame(raw, raw.index.isin(idxs))
    return idxs
