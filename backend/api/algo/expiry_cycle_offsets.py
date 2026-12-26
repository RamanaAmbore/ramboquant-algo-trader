"""Close-cycle offsets for the expiry watch (#114, #116, #125).

Every time here is an OFFSET in minutes from a resolved session boundary
(the DST-aware close from `expiry._resolve_exchange_close_utc`, the open
from the segment config), never a clock literal. One settings-backed place;
each value is clamped so a bad setting cannot move a step out of the session.
"""

from __future__ import annotations

# setting key -> (default minutes, min, max)
OFFSETS: dict[str, tuple[float, float, float]] = {
    # pre-close alert agents open this many minutes BEFORE the close (T-75)
    "expiry.preclose_alert_before_close_min": (75.0, 5.0, 240.0),
    # auto-close agents open this many minutes BEFORE the close (T-70)
    "expiry.auto_close_before_close_min": (70.0, 5.0, 240.0),
    # cycle 2 (re-scan of what is still open) places this many minutes BEFORE the close (T-25)
    "expiry.cycle2_place_before_close_min": (25.0, 2.0, 240.0),
    # cycle 2 hold before auto-release, minutes (cycle 1 uses expiry.close_hold_minutes)
    "expiry.cycle2_hold_minutes": (10.0, 0.0, 30.0),
    # R6: a cycle 2 hold auto-releases no later than this many minutes BEFORE the close (T-8)
    "expiry.latest_release_before_close_min": (8.0, 2.0, 30.0),
    # devolvement backfill runs this many minutes AFTER the MCX close (T+30)
    "expiry.devolve_backfill_after_close_min": (30.0, 1.0, 240.0),
    # urgent "legs still open" alert: this many minutes BEFORE the close
    "expiry.urgent_alert_before_close_min": (10.0, 1.0, 60.0),
    # "legs left open" report: this many minutes AFTER the close
    "expiry.post_close_report_after_min": (5.0, 0.0, 120.0),
    # how long after its start a step may still fire (missed-tick tolerance)
    "expiry.post_close_report_window_min": (60.0, 5.0, 240.0),
    # "HALT is holding back expiry closes" check: from this many minutes BEFORE the close
    "expiry.release_halt_check_before_close_min": (75.0, 5.0, 240.0),
    # dead-man check: this many minutes AFTER a close cycle's start
    "expiry.deadman_after_cycle_start_min": (5.0, 1.0, 30.0),
    # expiry-day readiness self-check: this many minutes AFTER the open
    "expiry.readiness_check_after_open_min": (5.0, 0.0, 240.0),
    "expiry.readiness_check_window_min": (30.0, 5.0, 240.0),
}


def offset_minutes(key: str) -> float:
    default, lo, hi = OFFSETS[key]
    try:
        from backend.shared.helpers.settings import get_float
        value = float(get_float(key, default))
    except Exception:
        value = default
    return max(lo, min(hi, value))


def alert_lead_minutes() -> float:
    return offset_minutes("expiry.preclose_alert_before_close_min")


def close_lead_minutes() -> float:
    return offset_minutes("expiry.auto_close_before_close_min")


def special_session_close_utc(exchange: str, day):
    """Close of a special session row for `exchange` on `day` in
    `exchange_schedule` (a date override wins over the regular session), as
    a UTC instant; None when that date has no open override row."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    try:
        from backend.api.helpers import exchange_clock
        gate = exchange_clock._exchange_to_gate(exchange)
        rows = exchange_clock._effective_gate_rows_for_date(gate, day) if gate else []
        closes = [r.close_time for r in rows
                  if r.date == day and r.is_open and r.close_time is not None]
    except Exception:
        return None
    if not closes:
        return None
    return datetime.combine(day, max(closes),
                            tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc)


def resolved_close_utc(exchange: str, day):
    """Session close of `exchange` on `day` as a UTC instant: a special
    session row for that date wins, otherwise the DST-aware regular close
    (MCX 23:55 in the US winter, 23:30 in US DST; NFO its schedule close).
    `expiry._resolve_exchange_close_utc` is the one implementation."""
    from backend.api.algo.expiry import _resolve_exchange_close_utc
    return _resolve_exchange_close_utc(exchange, day)


def close_hm(exchange: str, day) -> tuple:
    """(hour, minute) of the regular close of `exchange` on `day` from the
    schedule helper. When the schedule cannot answer (unknown exchange,
    unconfigured segment) this logs ERROR and uses the documented last-resort
    constant in `market_times`; it never invents a clock time here."""
    from backend.shared.helpers.date_time_utils import close_time_for_exchange
    hm = close_time_for_exchange(exchange, day)
    if hm is None:
        from backend.shared.helpers import market_times as _mt
        from backend.shared.helpers.ramboq_logger import get_logger
        get_logger(__name__).error(
            f"[EXPIRY-CLOSE-TIME] no schedule close for exchange {exchange!r} on {day}; "
            f"using the market_times last-resort equity close")
        hm = (_mt.NSE_CLOSE.hour, _mt.NSE_CLOSE.minute)
    return hm


# step -> (setting key, sign): minus = before the close, plus = after it.
CYCLE_STEPS: dict[str, tuple[str, int]] = {
    "preclose_alert":     ("expiry.preclose_alert_before_close_min", -1),
    "release_halt_check": ("expiry.release_halt_check_before_close_min", -1),
    "auto_close":         ("expiry.auto_close_before_close_min", -1),
    "cycle2_place":       ("expiry.cycle2_place_before_close_min", -1),
    "urgent_alert":       ("expiry.urgent_alert_before_close_min", -1),
    "post_close_report":  ("expiry.post_close_report_after_min", +1),
    "devolve_backfill":   ("expiry.devolve_backfill_after_close_min", +1),
}


def cycle_schedule(close_dt) -> dict:
    """Every close-cycle step as an instant derived from `close_dt` (the
    resolved close). The one table the cycle test and the docs read."""
    from datetime import timedelta
    return {step: close_dt + sign * timedelta(minutes=offset_minutes(key))
            for step, (key, sign) in CYCLE_STEPS.items()}
