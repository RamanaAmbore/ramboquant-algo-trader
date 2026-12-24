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
# Default of `algo.expiry_check_time` (settings) and of `market.claude_wait_until_ist`.
EXPIRY_CHECK_DEFAULT = _t(9, 20)
CLAUDE_WAIT_DEFAULT = _t(6, 45)
# Post-midnight guards (GAP-85). ASSUMPTION: the latest settlement snapshot
# (MCX winter close 23:55 + 15 min = 00:10) lands before this time, so a
# "post-midnight" run before it still belongs to the previous session day.
POST_MIDNIGHT_GUARD = _t(2, 0)
# Window in which the hedge/post-close housekeeping retry may run (after the
# post-midnight guard, before the overnight quiet period ends).
HEDGE_WINDOW_START = _t(2, 30)
HEDGE_WINDOW_END = _t(4, 0)


def hhmm(t: _t) -> str:
    return f"{t.hour:02d}:{t.minute:02d}"


NSE_OPEN_STR = hhmm(NSE_OPEN)
NSE_CLOSE_STR = hhmm(NSE_CLOSE)
EXPIRY_CHECK_DEFAULT_STR = hhmm(EXPIRY_CHECK_DEFAULT)
CLAUDE_WAIT_DEFAULT_STR = hhmm(CLAUDE_WAIT_DEFAULT)
HOLIDAY_REFRESH_STR = hhmm(HOLIDAY_REFRESH)


def parse_hhmm(raw, default: _t) -> _t:
    """`'05:30' -> time(5, 30)`; `default` on anything malformed."""
    try:
        hh, mm = (int(x) for x in str(raw).split(":", 1))
        return _t(hh, mm)
    except Exception:
        return default


def segment_hours_str(seg_cfg) -> "tuple[str, str]":
    """THE accessor for a YAML `market_segments` entry's legacy window
    (`hours_start`/`hours_end`), with the equity fallback in ONE place.
    GAP-80/81: no other module repeats the "09:15"/"15:30" defaults.
    MCX's real close is still resolved by `resolve_dst_aware_sessions()`."""
    cfg = seg_cfg or {}
    return (cfg.get("hours_start", NSE_OPEN_STR),
            cfg.get("hours_end", NSE_CLOSE_STR))


def segment_hours(seg_cfg) -> "tuple[_t, _t]":
    s, e = segment_hours_str(seg_cfg)
    return parse_hhmm(s, NSE_OPEN), parse_hhmm(e, NSE_CLOSE)


def holiday_refresh_time() -> _t:
    """Config `holiday_refresh_time` (default 05:30 IST) as a time; the one
    reader for the next-run slot, the catch-up check and the grammar metric."""
    try:
        from backend.shared.helpers.utils import config as _cfg
        raw = _cfg.get("holiday_refresh_time", "") or HOLIDAY_REFRESH_STR
    except Exception:
        raw = HOLIDAY_REFRESH_STR
    return parse_hhmm(raw, HOLIDAY_REFRESH)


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
    base = holiday_refresh_time()
    return (_dt(2000, 1, 1, base.hour, base.minute)
            + _td(minutes=MARKET_STATUS_REPORT_DELAY_MIN)).time()


def nse_close_on(d) -> _t:
    """NON-MCX close for calendar date *d*: the `exchange_schedule` row that
    governs that date (a special session or early close wins), else the
    NSE_CLOSE fallback. Used for 'prior-day close' model baselines (GAP-82)."""
    try:
        from backend.api.helpers.exchange_clock import _effective_gate_rows_for_date
        rows = _effective_gate_rows_for_date("NON-MCX", d)
    except Exception:
        return NSE_CLOSE
    # default rows: the 'regular' session only (not settlement / pre-open rows);
    # a date-override row (special session) is already the whole day.
    closes = [r.close_time for r in rows if r.close_time and r.open_time is not None
              and (r.date is not None or r.session_name == "regular")]
    return max(closes) if closes else NSE_CLOSE
