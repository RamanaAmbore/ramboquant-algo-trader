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
* `wait_for_session_roll()` — the cycle never starts before the current
  session's 08:00 IST roll (the prev-close-fix marker `_pcf_marker_date()`
  == today). Before it, the positions Day P&L still carries yesterday's
  realized profit; importing the same profit into realized P&L (NAV) would
  count it twice. The close reset is the ONLY trigger (2026-12-27): it runs on
  market-open days only, so weekends and holidays never start the Kite, Dhan or
  Groww refresh and no separate calendar check exists. A day whose marker never
  lands runs no refresh (the close reset's own failure is the alert) until the
  `PNL_SYNC_RESUME_DEADLINE` day-end skip.
* `kill_and_reap(proc)` — terminate a child subprocess and reap it (no orphan
  Playwright/Chromium when the owning task is cancelled on shutdown).
"""
import asyncio
from datetime import date, time as dtime
from backend.shared.helpers import market_times as _mt

PNL_SYNC_RESUME_DEADLINE = dtime(22, 0)
PNL_SYNC_GATE_EARLIEST = _mt.SESSION_RESET
PNL_SYNC_GATE_POLL_S = 60


async def session_roll_gate(now) -> str:
    """'go' | 'wait' | 'fallback' (past the day's deadline) for the daily sync.
    The close reset (the prev-close-fix marker == today, from 08:00) is the only
    trigger: it runs on market-open days only, so a weekend or holiday never
    reaches 'go' and the Kite, Dhan and Groww refreshes stay out of it without a
    separate calendar check (operator, 2026-12-27). An unreadable marker waits."""
    if now.time() >= PNL_SYNC_RESUME_DEADLINE:
        return "fallback"
    if now.time() >= PNL_SYNC_GATE_EARLIEST:
        from backend.api.background_tasks.session_cycle import _pcf_marker_date
        try:
            if await _pcf_marker_date() == now.date():
                return "go"
        except Exception:
            return "wait"
    return "wait"


async def wait_for_session_roll(now_fn, sleep=asyncio.sleep) -> bool:
    """Block until the sync may start. False = the IST day rolled while
    waiting (caller skips; the next day's wake-up owns it)."""
    start = now_fn().date()
    while True:
        now = now_fn()
        if now.date() != start:
            return False
        verdict = await session_roll_gate(now)
        if verdict == "go":
            return True
        if verdict == "fallback":
            return False
        await sleep(PNL_SYNC_GATE_POLL_S)


async def cli_session_roll_refusal(now_fn=None) -> "str | None":
    """Refusal text when an operator CLI P&L sync is started before the session
    roll (GAP-22): a run before the 08:00 prev-close marker imports yesterday's
    realized profit that positions Day P&L still carries, double counting it in
    NAV. None = go. `PNL_SYNC_SKIP_SESSION_ROLL_GATE=1` is the explicit override;
    the fallback verdict (marker never landed) is allowed, as in the background."""
    import os
    if os.environ.get("PNL_SYNC_SKIP_SESSION_ROLL_GATE") == "1":
        return None
    if now_fn is None:
        from backend.shared.helpers.date_time_utils import timestamp_indian as now_fn
    if await session_roll_gate(now_fn()) != "wait":
        return None
    return ("refusing to sync before the session roll (08:00 IST prev-close marker): realized "
            "profit would be counted twice in NAV. Re-run after it, or set "
            "PNL_SYNC_SKIP_SESSION_ROLL_GATE=1 to override.")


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


async def run_after_session_roll(cycle, now_fn) -> None:
    """Run `cycle()` once the session-roll gate opens; skip if the day rolled."""
    if not await wait_for_session_roll(now_fn):
        import logging
        logging.getLogger(__name__).info(
            "[PNL-SYNC] no close reset today (weekend, holiday or not yet run) -- no refresh today")
        return
    await cycle()
