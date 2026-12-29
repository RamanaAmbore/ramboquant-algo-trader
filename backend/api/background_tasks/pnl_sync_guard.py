"""Guards for the daily P&L sync (kept out of pnl_sync.py, which is near its size cap).

* `session_roll_gate` / `cli_session_roll_refusal` — no sync before the current
  session's 08:00 IST roll (the prev-close marker `_pcf_marker_date()` == today):
  until then the positions Day P&L still carries yesterday's realized profit, and
  importing it into realized P&L (NAV) would count it twice. The background run
  is ordered after the marker by the market cycle (`algo/market_cycle_pnl`); this
  gate protects an operator's CLI run.
* `PNL_SYNC_RESUME_DEADLINE` — no source sync starts at or after this IST time.
* `kill_and_reap(proc)` — terminate a child subprocess and reap it (no orphan
  Playwright/Chromium when the owning task is cancelled).
"""
import asyncio
from datetime import date, time as dtime
from backend.shared.helpers import market_times as _mt

PNL_SYNC_RESUME_DEADLINE = dtime(22, 0)
PNL_SYNC_GATE_EARLIEST = _mt.SESSION_RESET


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


async def cli_session_roll_refusal(now_fn=None) -> "str | None":
    """Refusal text when an operator CLI P&L sync is started before the session
    roll (GAP-22): a run before the 08:00 prev-close marker imports yesterday's
    realized profit that positions Day P&L still carries, double counting it in
    NAV. None = go. `PNL_SYNC_SKIP_SESSION_ROLL_GATE=1` is the explicit override;
    the fallback verdict (past the day's deadline) is allowed."""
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


async def kill_and_reap(proc) -> None:
    try:
        proc.kill()
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=10)
    except BaseException:  # noqa: BLE001 - reaping is best-effort, even mid-cancel
        pass

