"""Close-cycle offsets for the expiry watch (#114, #116, #125).

Every time here is an OFFSET in minutes from a resolved session boundary
(the DST-aware close from `expiry._resolve_exchange_close_utc`, the open
from the segment config), never a clock literal. One settings-backed place;
each value is clamped so a bad setting cannot move a step out of the session.
"""

from __future__ import annotations

# setting key -> (default minutes, min, max)
OFFSETS: dict[str, tuple[float, float, float]] = {
    # urgent "legs still open" alert: this many minutes BEFORE the close
    "expiry.urgent_alert_before_close_min": (10.0, 1.0, 60.0),
    # "legs left open" report: this many minutes AFTER the close
    "expiry.post_close_report_after_min": (5.0, 0.0, 120.0),
    # how long after its start a step may still fire (missed-tick tolerance)
    "expiry.post_close_report_window_min": (60.0, 5.0, 240.0),
    # "HALT is holding back expiry closes" check: from this many minutes BEFORE the close
    "expiry.release_halt_check_before_close_min": (65.0, 5.0, 240.0),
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
