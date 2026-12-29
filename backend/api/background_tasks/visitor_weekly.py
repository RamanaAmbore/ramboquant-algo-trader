"""Once-a-week guard of the visitor Telegram (GAP-51, #25).

The weekly digest is sent by the market cycle's `visitor_log` task on the Sunday report
day. `task_markers.visitor_weekly_sent_date` records the report day whose digest went out,
so a retry or a restart of that task never sends it twice.
"""
from __future__ import annotations

from datetime import date

MARKER_KEY = "task_markers.visitor_weekly_sent_date"


def already_sent(day: date) -> bool:
    """True when `day`'s digest (or a later one) went out; an unreadable marker never
    triggers a send."""
    from backend.shared.helpers.settings import get_string
    try:
        return get_string(MARKER_KEY, "") >= day.isoformat()
    except Exception:
        return True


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
