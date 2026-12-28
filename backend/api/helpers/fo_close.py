"""The stock-market gate row lasts until the F&O close (#140).

The ``exchange_schedule`` NON-MCX default row keeps the cash close (it also
answers for cash, expiry timing and order hours). Readers of the gate's day
(snapshot time, ticker teardown, connectivity, sentinels) get a read-time copy
that ends at the F&O close; date rows apply to both as written.
"""
from __future__ import annotations

from datetime import time
from types import SimpleNamespace

from backend.shared import exchanges as _exchanges
from backend.shared.helpers import derivatives_hours as _dh

_FIELDS = ("gate", "exchanges", "date", "weekdays", "session_name", "is_open", "open_time",
           "close_time", "snapshot_time", "snapshot_reset_time", "reason", "source")


def _extend(row, fo: time):
    close = getattr(row, "close_time", None)
    dated = getattr(row, "date", None)
    if not isinstance(close, time) or close >= fo or getattr(row, "open_time", None) is None:
        return row
    if dated is not None:
        from backend.api.helpers.market_status_resolver import _is_today_pin
        if not _is_today_pin(row):
            return row
    if not any(_dh.is_derivatives(e) for e in (row.exchanges or [])):
        return row
    out = SimpleNamespace(**{f: getattr(row, f, None) for f in _FIELDS})
    out.close_time, out.cash_close = fo, close
    if isinstance(out.snapshot_time, time) and out.snapshot_time <= fo:
        out.snapshot_time = None  # derive from the later close
    return out


def extend_rows(rows: list) -> list:
    fo = _dh.close_time()
    return rows if fo is None else [_extend(r, fo) for r in rows]


def clamp(row, exchange: str, row_open: bool, now) -> bool:
    """Cash (NSE/BSE) keeps its own close inside an extended row."""
    cash = getattr(row, "cash_close", None)
    if not row_open or not isinstance(cash, time):
        return row_open
    if _exchanges.hours_group_for_exchange(exchange) != "equity":
        return row_open
    return now.time().replace(second=0, microsecond=0) < cash
