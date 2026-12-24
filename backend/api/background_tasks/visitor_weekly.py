"""Restart-safe weekly visitor Telegram (GAP-51, #25).

The weekly visitor digest is sent by the scheduled run on the Sunday report
day. A process restart around that instant (a deploy at 23:35) used to lose it:
the startup pass runs with Telegram suppressed and the next fire is a day away.

`task_markers.visitor_weekly_sent_date` records the report day (a Sunday) whose
digest went out. On startup `weekly_catchup_day` returns that Sunday when its
send time has passed within `CATCHUP_MAX_AGE`, and no marker says it was sent.
"""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta

MARKER_KEY = "task_markers.visitor_weekly_sent_date"
CATCHUP_MAX_AGE = timedelta(hours=48)   # older than this the digest is stale: skip
_SUNDAY = 6


def due_sunday(now: datetime, hh: int, mm: int) -> "tuple[date, datetime]":
    """(report day, send instant) of the most recent Sunday report whose send
    time is <= now. A 00:00 winter report fires just after midnight Monday."""
    d = now.date()
    while True:
        while d.weekday() != _SUNDAY:
            d -= timedelta(days=1)
        send = datetime.combine(d, dtime(hh, mm), tzinfo=now.tzinfo)
        if hh == 0:
            send += timedelta(days=1)
        if send <= now:
            return d, send
        d -= timedelta(days=1)


async def weekly_catchup_day(now: datetime, hh: int, mm: int) -> "date | None":
    """The Sunday report day to send now (missed by a restart), or None."""
    from backend.shared.helpers.settings import get_string
    day, send = due_sunday(now, hh, mm)
    if now - send > CATCHUP_MAX_AGE:
        return None
    try:
        if get_string(MARKER_KEY, "") >= day.isoformat():
            return None
    except Exception:
        return None  # an unreadable marker never triggers a send
    return day


async def mark_sent(day: date) -> None:
    import os
    if os.environ.get("PYTEST_RUNNING"):
        return
    try:
        from backend.shared.helpers.settings import set_string
        await set_string(MARKER_KEY, day.isoformat(), category="task_markers",
                         description="Report day (Sunday) of the last weekly visitor Telegram sent.")
    except Exception as e:  # a marker failure never fails the report
        import logging
        logging.getLogger(__name__).warning("visitor weekly marker not written: %s", e)


async def startup_due_day(now: datetime, clock_fn) -> "date | None":
    """`weekly_catchup_day` with the configured report clock; never raises."""
    try:
        from backend.shared.helpers.settings import get_string
        hh, mm = clock_fn(get_string("visitors.report_time_ist", "auto"), now.date())
        return await weekly_catchup_day(now, hh, mm)
    except Exception:
        return None
