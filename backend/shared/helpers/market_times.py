"""Last-resort market-hour constants, the ONLY place a bare market-hour
time may be written in backend code (ratchet: tests/test_market_hour_literals.py).

The authoritative values are the `exchange_schedule` rows, read through
`backend.api.helpers.exchange_clock` and, for the MCX evening close,
`date_time_utils.mcx_close_time()`. Use these constants only as a documented
fallback when that data is unavailable (cold cache, DB error, missing YAML
key), or for fixed non-schedule boundaries named below.
"""
from datetime import datetime as _dt, time as _t, timedelta as _td

# Equity (NSE/BSE/NFO/BFO) continuous session; fallback only.
NSE_PREOPEN = _t(9, 0)  # NSE pre-open order collection starts
NSE_OPEN = _t(9, 15)
NSE_CLOSE = _t(15, 30)
# MCX morning open; the evening close is date_time_utils.mcx_close_time().
MCX_OPEN = _t(9, 0)
# MCX non-agri evening close by US DST: summer / winter (rule in mcx_hours).
MCX_CLOSE_DST = _t(23, 30)
MCX_CLOSE_STD = _t(23, 55)
# Pre-DST-aware default of visitors.report_time_ist; now treated as "auto".
LEGACY_VISITOR_REPORT_TIME = "23:35"
# MCX evening session start on equity holidays.
MCX_EVENING_OPEN = _t(17, 0)
# exchange_schedule seed gate open and the session-day boundary
# (snapshot_reset_time): previous-close baseline cutoff, new-session pin.
SESSION_RESET = _t(8, 0)
# Minutes between a close and its settlement snapshot (exchange_clock default).
SNAPSHOT_OFFSET_MIN = 15
# Fixed same-day clamp / midnight arithmetic (not a market event).
DAY_END = _t(23, 59)
# Daily holiday refresh and the market-status report that follows it.
HOLIDAY_REFRESH = _t(5, 30)
MARKET_STATUS_REPORT_DELAY_MIN = 5


def hhmm(t: _t) -> str:
    return f"{t.hour:02d}:{t.minute:02d}"


NSE_OPEN_STR = hhmm(NSE_OPEN)
NSE_CLOSE_STR = hhmm(NSE_CLOSE)


def nse_snapshot_time() -> _t:
    """NON-MCX settlement snapshot time: the exchange_schedule row's
    effective snapshot time (close + 15 min unless overridden); NSE close
    + the default offset when the row is unavailable."""
    t = None
    try:
        from backend.api.helpers.exchange_clock import (
            _effective_gate_rows, _effective_snapshot_time,
        )
        rows = _effective_gate_rows("NON-MCX")
        t = _effective_snapshot_time(rows[0]) if rows else None
    except Exception:
        t = None
    return t if t is not None else _fallback_snapshot()


def _fallback_snapshot() -> _t:
    return (_dt(2000, 1, 1, NSE_CLOSE.hour, NSE_CLOSE.minute)
            + _td(minutes=SNAPSHOT_OFFSET_MIN)).time()


def market_status_report_start() -> _t:
    """Earliest time the market-status report may fire: the daily holiday
    refresh time (config `holiday_refresh_time`) plus the report delay."""
    base = HOLIDAY_REFRESH
    try:
        from backend.shared.helpers.utils import config as _cfg
        raw = str(_cfg.get("holiday_refresh_time", "") or hhmm(HOLIDAY_REFRESH))
        hh, mm = (int(x) for x in raw.split(":", 1))
        base = _t(hh, mm)
    except Exception:
        base = HOLIDAY_REFRESH
    return (_dt(2000, 1, 1, base.hour, base.minute)
            + _td(minutes=MARKET_STATUS_REPORT_DELAY_MIN)).time()
