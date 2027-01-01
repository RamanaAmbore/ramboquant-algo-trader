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
    """Minutes for `key`. The cycle timing keys come from the expiry close
    agent's own parameters (#127); the setting is read only when no agent is
    registered for the exchange (kept for one release)."""
    default, lo, hi = OFFSETS[key]
    from backend.api.algo.expiry_cycle_config import agent_setting
    from_agent = agent_setting(key)
    if from_agent is not None:
        return max(0.0, from_agent)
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


def _special_session_rows(exchange: str, day) -> list:
    """Open `exchange_schedule` override rows of `exchange` for `day`: the ONE
    special-session source of the expiry close (#98, #110 R12). An MCX
    today-pin is left out: that close follows the US DST rule, never the stored
    default the pin copies. Off MCX the pin keeps today's close after an edit."""
    try:
        from backend.api.helpers import exchange_clock, market_status_resolver as msr
        gate = exchange_clock._exchange_to_gate(exchange)
        rows = exchange_clock._effective_gate_rows_for_date(gate, day) if gate else []
        return [r for r in rows if r.date == day and r.is_open
                and not (gate == "MCX" and msr._is_today_pin(r))]
    except Exception:
        return []


def _ist_instant(day, t):
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    return datetime.combine(day, t, tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc)


def special_session_close_utc(exchange: str, day):
    """Close of a special session row for `exchange` on `day` in
    `exchange_schedule` (a date override wins over the regular session), as
    a UTC instant; None when that date has no open override row."""
    # A today-pin row is stretched to the F&O close; its `cash_close` is the anchor (#140).
    closes = [getattr(r, "cash_close", None) or r.close_time
              for r in _special_session_rows(exchange, day) if r.close_time is not None]
    return _ist_instant(day, max(closes)) if closes else None


def resolved_close_utc(exchange: str, day, regular=None):
    """THE session close of `exchange` on `day` as a UTC instant, read by the
    hold deadline, the cycle trigger, the dead-man check, the terminal check
    and the rejection-hold deadline (R12): a special session row for that
    date wins, otherwise the DST-aware regular close (MCX 23:55 in the US
    winter, 23:30 in US DST; NFO its schedule close). `regular` is a caller's
    own already-resolved regular close (the engine's per-pass value)."""
    special = special_session_close_utc(exchange, day)
    if special is not None:
        return special
    if regular is not None:
        return regular()
    from backend.api.algo.expiry import _resolve_exchange_close_utc
    return _resolve_exchange_close_utc(exchange, day)


def resolved_open_time(exchange: str, day):
    """Session open of `exchange` on `day` (IST time of day) for checks that
    count from the open (readiness): a special session row wins, otherwise
    the widest regular market window's open."""
    from backend.api.helpers.market_status_resolver import _is_today_pin
    opens = [r.open_time for r in _special_session_rows(exchange, day)
             if r.open_time is not None and not _is_today_pin(r)]
    from backend.shared.helpers.date_time_utils import _widest_market_window
    usual = _widest_market_window(day)[0]
    return max(min(opens), usual) if opens else usual


def close_hm(exchange: str, day) -> tuple:
    """(hour, minute) of the regular close of `exchange` on `day` from the
    schedule helper. When the schedule cannot answer (unknown exchange,
    unconfigured segment) this logs ERROR and uses the documented last-resort
    constant in `market_times`; it never invents a clock time here."""
    from backend.shared.helpers.date_time_utils import close_time_for_exchange
    from backend.shared.helpers.derivatives_hours import cash_exchange, is_derivatives
    # #140: the expiry close anchors on the EARLIEST close among expiring contracts
    # (index F&O, at the cash close), not on the F&O close.
    hm = close_time_for_exchange(cash_exchange(exchange) if is_derivatives(exchange) else exchange, day)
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
