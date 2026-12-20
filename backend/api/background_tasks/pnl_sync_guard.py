"""Restart/lifecycle guards for the daily P&L sync cycle (kept out of
pnl_sync.py, which is at its file-size cap).

* `cycle_done_on(day)` — the cycle's own done marker (`_PNL_SYNC_CYCLE_MARKER_KEY`,
  written only when a cycle FINISHES) already equals `day`. A restart that lands
  inside the 05:30-08:00 holiday-refresh window (whose own marker is written only
  at the end of `_do_all()`, which can retry until 08:00) must not re-run a cycle
  that already finished today: each re-run is a Kite Console Playwright login.
* `PNL_SYNC_RESUME_DEADLINE` — a restart-resume never begins after this IST time,
  so a multi-hour Kite retry sequence is not started late in the day only to be
  abandoned at the day rollover.
* `kill_and_reap(proc)` — terminate a child subprocess and reap it (no orphan
  Playwright/Chromium when the owning task is cancelled on shutdown).
"""
import asyncio
from datetime import date, time as dtime

PNL_SYNC_RESUME_DEADLINE = dtime(22, 0)


def cycle_done_on(day: date) -> bool:
    from backend.api.background_tasks.pnl_sync import _PNL_SYNC_CYCLE_MARKER_KEY
    from backend.shared.helpers.settings import get_string
    try:
        return get_string(_PNL_SYNC_CYCLE_MARKER_KEY, "") == day.isoformat()
    except Exception:
        return False  # unknown marker never blocks a sync


async def kill_and_reap(proc) -> None:
    try:
        proc.kill()
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=10)
    except BaseException:  # noqa: BLE001 - reaping is best-effort, even mid-cancel
        pass
