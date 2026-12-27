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
  count it twice. Non-trading days skip the gate (positions are frozen, no
  double count); a trading day whose marker never lands is released at
  `PNL_SYNC_GATE_FALLBACK` with a CRITICAL log rather than deadlocking.
* `kill_and_reap(proc)` — terminate a child subprocess and reap it (no orphan
  Playwright/Chromium when the owning task is cancelled on shutdown).
"""
import asyncio
from datetime import date, time as dtime
from backend.shared.helpers import market_times as _mt

PNL_SYNC_RESUME_DEADLINE = dtime(22, 0)
PNL_SYNC_GATE_EARLIEST = _mt.SESSION_RESET
PNL_SYNC_GATE_FALLBACK = dtime(12, 0)
PNL_SYNC_GATE_POLL_S = 60


async def session_roll_gate(now) -> str:
    """'go' | 'wait' | 'fallback' for the daily sync at IST `now`."""
    from backend.api.helpers.exchange_clock import is_trading_day_today
    today = now.date()
    if now.time() >= PNL_SYNC_RESUME_DEADLINE:
        return "fallback"
    if not is_trading_day_today(today):
        return "go"  # frozen session: no Day P&L to double count
    if now.time() >= PNL_SYNC_GATE_EARLIEST:
        from backend.api.background_tasks.session_cycle import _pcf_marker_date
        try:
            if await _pcf_marker_date() == today:
                return "go"
        except Exception:
            return "go"  # unknown marker never blocks a sync
    return "fallback" if now.time() >= PNL_SYNC_GATE_FALLBACK else "wait"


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
            if now.time() >= PNL_SYNC_RESUME_DEADLINE:
                return False
            import logging
            logging.getLogger(__name__).critical(
                "[PNL-SYNC] session-roll marker absent at %s on a trading day -- "
                "releasing the sync anyway; realized P&L may overlap Day P&L "
                "until the next snapshot", now.strftime("%H:%M"))
            return True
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


def broker_refresh_due(day: date) -> bool:
    """The non-Kite brokers' (Dhan, a future Groww) P&L / trade / ledger refresh
    belongs to the close reset of a market-open day, like Kite's own plan. A
    weekend or holiday has no reset, so it is not due (a refresh then would
    overlap the Day P&L still held in positions). The calendar decides; an
    unreadable calendar fails open to due, as `is_trading_day_today` does."""
    import logging
    from backend.api.helpers.exchange_clock import is_trading_day_today
    due = is_trading_day_today(day)
    if not due:
        logging.getLogger(__name__).info(
            "[PNL-SYNC] %s is not a market-open day: no close reset, broker refresh steps skipped", day)
    return due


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
        logging.getLogger(__name__).warning(
            "[PNL-SYNC] day rolled before the session-roll gate opened -- skipping today")
        return
    await cycle()
