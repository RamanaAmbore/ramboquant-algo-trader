"""Operator-edit guards for exchange_schedule rows (GAP-25, GAP-55)."""
from __future__ import annotations

from datetime import datetime, time

from litestar.exceptions import HTTPException

_ONCE_PER_DAY = ("close_time", "snapshot_time")


def check_edit_vs_clock(old, data, now: datetime) -> None:
    """Refuse an edit to TODAY's row that moves a once-per-day trigger
    (`close_time`, `snapshot_time`) to a clock time that has already passed.

    Such an edit makes the ticker unsubscribe, MCX stop and NAV fire at once
    mid-session and latch for the day (GAP-25). A value left unchanged, or
    moved later than now, or any edit to another date, is allowed."""
    if data.date != now.date():
        return
    for name in _ONCE_PER_DAY:
        new: time | None = getattr(data, name)
        if new is None or new >= now.time():
            continue
        if old is not None and getattr(old, name) == new:
            continue
        raise HTTPException(
            status_code=409,
            detail=f"{name} {new:%H:%M} has already passed today; editing today's "
                   "row to a past time would fire the day's once-only jobs at once. "
                   "Use a future time or edit a future date.",
        )


def resolved_source(old, data) -> str:
    """Keep `source='system'` when an edit leaves `close_time` unchanged, so
    the MCX DST sync (which touches only system rows) keeps maintaining it
    (GAP-55). Changing `close_time` hands the row to the operator, as does any
    edit of a holiday-feed row, so the feed never removes the operator's hours."""
    if getattr(old, "source", None) == "nse_auto":
        return "operator"
    if getattr(old, "source", None) == "system" and data.close_time == old.close_time:
        return "system"
    return data.source


def needs_today_pin(old, data, now: datetime) -> bool:
    """True when an edit of a DEFAULT (weekday) row shortens a once-per-day
    trigger to a clock time that has already passed today (GAP-25).

    Applying it as-is would fire the ticker unsubscribe / MCX stop / NAV at once
    and latch. Operator decision 2026-12-25: the shortened time takes effect
    from the next session, so today keeps the old values via a pinned
    date-override row (see `today_pin_fields`)."""
    if old is None or old.date is not None or data.date is not None:
        return False
    if old.weekdays and now.weekday() not in old.weekdays:
        return False
    for name in _ONCE_PER_DAY:
        new, prev = getattr(data, name), getattr(old, name)
        if new is not None and prev is not None and new < prev and new < now.time():
            return True
    return False


def today_pin_fields(old, now: datetime) -> dict:
    """Constructor kwargs for today's pinned override: a copy of the row as it
    was before the edit, dated today, so today's jobs see unchanged times."""
    return dict(
        gate=old.gate, exchanges=list(old.exchanges or []), date=now.date(),
        weekdays=None, session_name=old.session_name, is_open=old.is_open,
        open_time=old.open_time, close_time=old.close_time,
        snapshot_time=old.snapshot_time, snapshot_reset_time=old.snapshot_reset_time,
        reason="pinned: a shortened close/snapshot time takes effect next session",
        source="system",
    )
