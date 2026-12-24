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
    # GAP-19: the window is a full CLOSE_SUMMARY_WINDOW even when the clamped
    # winter trigger (23:59) leaves it running past midnight (it used to be
    # cut at 00:00, a one-minute window with no catch-up). See active_close_window.
    return trigger, trigger + CLOSE_SUMMARY_WINDOW


def active_close_window(now: datetime, hours_end: dtime, offset_min: int):
    """(day, trigger, deadline) of the close-summary window `now` can act on.

    `day` is the trading day the summary belongs to: today's window once its
    trigger has passed, else yesterday's if that window still runs past midnight
    (winter). Marker and in-memory latch are keyed on `day`, not the wall date.
    """
    t, d = close_window(now, hours_end, offset_min)
    if now >= t:
        return now.date(), t, d
    yday = now - timedelta(days=1)
    yt, yd = close_window(yday, hours_end, offset_min)
    if yt <= now < yd:
        return yday.date(), yt, yd
    return now.date(), t, d


# GAP-33: bounded in-process retry budget for a send that raised before its
# done marker was written (marker-after-send is at-least-once; the cap keeps a
# persistent failure from looping every 30 s until the window closes).
_RETRY_MAX = 3
_retries: "dict[tuple[str, date], int]" = {}


def retry_allowed(job: str, day: date) -> bool:
    """Count one failed attempt of `job` for `day`; True while within budget."""
    n = _retries.get((job, day), 0) + 1
    _retries[(job, day)] = n
    for k in [k for k in _retries if k[1] < day]:
        del _retries[k]
    return n < _RETRY_MAX
