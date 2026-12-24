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
    (GAP-55). Changing `close_time` hands the row to the operator."""
    if getattr(old, "source", None) == "system" and data.close_time == old.close_time:
        return "system"
    return data.source
