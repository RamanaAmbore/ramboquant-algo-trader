"""Restart-safe done markers + trigger window for the post-market cron
(`_run_close_once`, `_run_nav_compute_once`).

Both used to latch only in process memory (`state[...]`), so a restart after the
trigger repeated the close summary (live broker fetches while MCX is closed) and
re-ran the NAV compute, whose `write_nav_snapshot` upsert can replace a clean row
with a cold-cache recompute. A marker is written only AFTER a successful send /
non-skipped write, and read at the top of each run:

* `task_markers.close_summary_done_date` — IST date the MCX close summary was sent.
* `task_markers.nav_compute_done_date`   — IST date a NAV row was written (not skipped).

`close_window()` also bounds the close summary: it never fires before its trigger
nor after `CLOSE_SUMMARY_WINDOW` (capped at midnight), so a late restart never sends
a stale "close" report. The NAV compute keeps midnight as its bound on purpose: the
force-write guarantee depends on the window running to the end of the day.
"""
import os
from datetime import date, datetime, time as dtime, timedelta

CLOSE_KEY = "task_markers.close_summary_done_date"
NAV_KEY = "task_markers.nav_compute_done_date"
CLOSE_SUMMARY_WINDOW = timedelta(minutes=60)

# Marker WRITES are skipped under pytest (they would hit the developer's real DB)
# unless a test opts in.
_IO_IN_TESTS = False


def marker_is(key: str, day: date) -> bool:
    from backend.shared.helpers.settings import get_string
    try:
        return get_string(key, "") == day.isoformat()
    except Exception:
        return False  # an unreadable marker never suppresses a send


async def mark_done(key: str, day: date) -> None:
    if os.environ.get("PYTEST_RUNNING") and not _IO_IN_TESTS:
        return
    try:
        from backend.shared.helpers.settings import set_string
        await set_string(
            key, day.isoformat(), category="task_markers",
            description="Last IST date this post-market job completed "
                        "(restart-safety marker).",
        )
    except Exception as exc:  # a marker failure must never fail the job
        from backend.shared.helpers.ramboq_logger import get_logger
        get_logger(__name__).warning(f"post-market marker {key} not written: {exc}")


def close_window(now: datetime, hours_end: dtime, offset_min: int) -> "tuple[datetime, datetime]":
    """(trigger, deadline) for today's MCX close summary. A trigger that would
    cross midnight (winter non-agri close 23:55 + 15 min = 00:10 tomorrow) is
    clamped to 23:59 today — the same-day clamp `_run_nav_compute_once` uses."""
    today = now.date()
    trigger = datetime.combine(today, hours_end, tzinfo=now.tzinfo) + timedelta(minutes=offset_min)
    if trigger.date() != today:
        trigger = datetime.combine(today, dtime(23, 59), tzinfo=now.tzinfo)
    midnight = datetime.combine(today + timedelta(days=1), dtime(0, 0), tzinfo=now.tzinfo)
    return trigger, min(trigger + CLOSE_SUMMARY_WINDOW, midnight)
