"""MCX evening-close helpers (DST rule, schedule row, visitor-report clock).

Re-exported from `date_time_utils`; `timestamp_indian` is imported lazily
so this module has no import-time dependency on it (no cycle).
"""
from datetime import datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_US_EASTERN_TZ = ZoneInfo("America/New_York")


def mcx_dst_rule_close_time(d) -> dtime:
    """The DST rule for MCX non-agri close: 23:30 IST while US daylight
    saving is on, 23:55 IST otherwise. Pure (no DB, no cache); the single
    place the rule is written. `derivatives.mcx_non_agri_close_time()`
    delegates here."""
    anchor = datetime(d.year, d.month, d.day, 12, 0, tzinfo=_US_EASTERN_TZ)
    return _mt.MCX_CLOSE_DST if anchor.dst() else _mt.MCX_CLOSE_STD


def mcx_close_time(d=None) -> dtime:
    """MCX evening close for date `d` (default: today IST). Follows the
    `exchange_schedule` MCX row when the in-process cache holds a row with
    a close time governing `d` (an operator edit or a special-session
    override wins), else the DST rule. Never a bare 23:30."""
    if d is None:
        from backend.shared.helpers.date_time_utils import timestamp_indian
        d = timestamp_indian().date()
    try:
        from backend.api.helpers import exchange_clock
        if exchange_clock._CACHE:
            for row in exchange_clock._effective_gate_rows_for_date("MCX", d):
                if row.close_time is not None:
                    return row.close_time
    except Exception as e:
        logger.debug("mcx_close_time: schedule row unavailable, using the rule: %s", e)
    try:
        from backend.api.algo.derivatives import mcx_non_agri_close_time
        return mcx_non_agri_close_time(d)
    except Exception:
        return mcx_dst_rule_close_time(d)


def mcx_report_clock(time_str: str, today) -> "tuple[int, int]":
    """Resolve the visitor report fire time (hour, minute) for `today`.
    "auto", empty, or the legacy default (market_times.LEGACY_VISITOR_REPORT_TIME) mean MCX close + 5
    minutes (23:35 in US daylight saving, 00:00 in winter); anything else
    must be a valid HH:MM and is used as typed. Raises ValueError on a
    malformed explicit value."""
    raw = (time_str or "").strip().lower()
    if raw in ("", "auto", _mt.LEGACY_VISITOR_REPORT_TIME):
        close = mcx_close_time(today)
        fire = (datetime.combine(today, close) + timedelta(minutes=5)).time()
        return fire.hour, fire.minute
    hh_s, mm_s = raw.split(":", 1)
    hh, mm = int(hh_s), int(mm_s)
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(f"out-of-range: {time_str}")
    return hh, mm


def mcx_gate_default_close(today=None) -> dtime:
    """Fallback MCX close when the schedule read fails: the DST rule
    (23:30 in US daylight saving, 23:55 otherwise), never a bare 23:30."""
    from backend.shared.helpers.date_time_utils import timestamp_indian
    return mcx_dst_rule_close_time(today or timestamp_indian().date())


def next_mcx_close_fire(now_naive, offset_min: int):
    """(fire datetime, session date) of the next MCX close + `offset_min`
    strictly after the naive IST `now_naive`."""
    base = now_naive.date()
    for day in (base - timedelta(days=1), base, base + timedelta(days=1)):
        cand = datetime.combine(day, mcx_close_time(day)) + timedelta(minutes=offset_min)
        if cand > now_naive:
            return cand, day


def mcx_close_hm(d, hour=None, minute=None) -> "tuple[int, int]":
    """(hour, minute) of the MCX close for `d`; an explicit pair wins."""
    if hour is not None and minute is not None:
        return hour, minute
    c = mcx_close_time(d)
    return c.hour, c.minute
