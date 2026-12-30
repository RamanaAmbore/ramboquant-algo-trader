"""One session anchor (#39, DRV-06): the start of the `[SESSION_RESET, next
SESSION_RESET)` IST trading-session window a moment falls into.

Every cutoff in the codebase (Python datetimes, session dates, the SQL
`captured_at` expression) derives from `market_times.SESSION_RESET` through
the functions below, so an override of the reset moves them together.
Pure functions, no I/O.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from backend.shared.helpers import market_times as _mt

_IST = ZoneInfo("Asia/Kolkata")


def _reset_offset() -> timedelta:
    return timedelta(hours=_mt.SESSION_RESET.hour, minutes=_mt.SESSION_RESET.minute)


def session_date_of(ref: datetime) -> date:
    """Trading-session calendar date of *ref* (naive input is read as UTC)."""
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    return (ref.astimezone(_IST) - _reset_offset()).date()


def session_anchor(ref: datetime) -> datetime:
    """IST-aware start of the session window *ref* falls into."""
    return datetime.combine(session_date_of(ref), _mt.SESSION_RESET, tzinfo=_IST)


def seconds_to_reset(ref: "datetime | None" = None) -> float:
    """Seconds until the next session reset: how long a price of this session may be kept."""
    ref = ref or datetime.now(_IST)
    return (session_anchor(ref) + timedelta(days=1) - ref).total_seconds()


def session_anchor_sql(col: str = "captured_at") -> str:
    """SQL twin of `session_anchor` over timestamptz column *col*."""
    total_min = _mt.SESSION_RESET.hour * 60 + _mt.SESSION_RESET.minute
    if total_min % 60 == 0:
        iv = f"{total_min // 60} hours"
    else:
        iv = f"{total_min} minutes"
    return (
        f"(date_trunc('day', ({col} AT TIME ZONE 'Asia/Kolkata') - INTERVAL '{iv}')"
        f" + INTERVAL '{iv}') AT TIME ZONE 'Asia/Kolkata'"
    )


def eod_snapshot_cutoff(now: datetime) -> datetime:
    """Upper bound for "latest EOD snapshot" reads (shared by holdings and
    positions, #39): Mon-Fri tomorrow 00:00 IST (includes any EOD snapshot
    written today); Saturday 02:00 (includes the MCX post-midnight settlement,
    excludes Saturday sessions); Sunday the Saturday 02:00 boundary again.
    *now* is IST-aware."""
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    guard = timedelta(hours=_mt.POST_MIDNIGHT_GUARD.hour, minutes=_mt.POST_MIDNIGHT_GUARD.minute)
    wd = now.weekday()
    if wd == 5:
        return midnight + guard
    if wd == 6:
        return midnight - timedelta(days=1) + guard
    return midnight + timedelta(days=1)
