"""pnl_sync: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
from datetime import date, datetime, timedelta, time as dtime
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.api.background_tasks._common import logger
from backend.api.background_tasks.pnl_sync_guard import PNL_SYNC_RESUME_DEADLINE, broker_refresh_due, cycle_done_on, kill_and_reap, run_after_session_roll


# ═════════════════════════════════════════════════════════════════════════
#  Daily P&L/tradebook/ledger incremental sync (2026-12-01)
# ═════════════════════════════════════════════════════════════════════════
#
# Operator instruction: "there is a 5:30 event, you can add refresh to it
# with no negative consequence to existing 5:30 event" — piggybacks on the
# SAME 05:30 IST wake-up `_task_holiday_refresh` already uses, via the
# identical fire-and-forget spawn shape `_spawn_daily_content_refresh`
# (above) already established: a module-level task handle guards against
# a double-spawn race, the spawned task is NEVER awaited inline (a slow or
# hung sync run must never delay `_task_holiday_refresh`'s own
# retry-until-08:00 loop, and vice versa — the only thing shared is the
# wake-up MOMENT, not either task's outcome), and its own body is wrapped
# in try/except since it isn't `_supervised`.
#
# Unlike the content-refresh cycle (a Gemini/RSS call made directly from
# this process), the actual sync work is a SEPARATE OS SUBPROCESS per step
# (`asyncio.create_subprocess_exec`, the same pattern `_task_perf_snapshot`
# already uses for `perf_baseline.py`/`perf_capture_run.sh`) — never an
# in-process import of `scripts.kite_console_pnl_sync`/`scripts.dhan_pnl_sync`.
# `kite_console_pnl_sync.py` drives a real Playwright browser; running
# browser automation inside `ramboq_api`'s own event loop/process is the
# same OOM/blocking risk class as the Aug 11-12 2026 incident documented
# elsewhere in CLAUDE.md — this module's whole design, right down to the
# perf-snapshot precedent it borrows from, exists to avoid repeating it.
#
# Prod-only (same gate `_daily_content_generation_enabled()` uses, same
# reasoning): both scripts hit real, shared-budget/rate-limited external
# resources (a real Kite Console browser session, Dhan's REST API) tied to
# the SAME real broker accounts regardless of which environment's process
# triggers them — running this on both dev and prod would double real
# external traffic against those accounts for no benefit, the exact
# problem that gate already exists to prevent for Gemini/RSS. Dev's own
# `broker_pnl_history` copy (in `ramboq_dev`) simply does not get a daily
# automated refresh today; an operator-triggered manual run (backfill or
# otherwise) against dev remains unaffected by this gate.
#
# Each of the three steps below reconciles against `daily_book` and alerts
# on a genuine disagreement ENTIRELY INSIDE the script itself (see
# `_run_reconciliation_and_alert()` in kite_console_pnl_sync.py and the
# mirrored Dhan call) — this wrapper's own job is only to launch each
# step, give it a generous timeout, and make sure a LAUNCH failure or a
# timeout (a failure mode the script's own alerting never gets a chance to
# see, since it never got to run) is never silent. One step's failure
# never blocks the next — e.g. a Dhan outage must not skip Kite's sync,
# and a tradebook/ledger sync failure must still let `derive-pnl` attempt
# a best-effort run against whatever tradebook data already exists.

_PNL_SYNC_TASK: "asyncio.Task | None" = None


# Generous but bounded — a real Kite Console Playwright session across
# several accounts can legitimately take minutes; this runs once a day in
# the background, never time-critical to the second. `_task_holiday_refresh`
# is never blocked waiting on this (see module comment above), so a long
# step here has no knock-on effect on anything else.
_PNL_SYNC_STEP_TIMEOUT_S = 900


# 2026-12-04 — the Kite Console step's FIRST-EVER clean run (confirmed
# live: 2026-12-03, killed at the 900s cap while still making real
# progress — tradebook/ledger files for both accounts were still
# landing at 00:11, 11 minutes in) needs far longer than every
# subsequent run will: `mark_synced_through()` is written only once, at
# the very end of a successful run, so a run killed mid-way never
# records progress and the NEXT day's run restarts the SAME large
# backfill-shaped scrape from scratch — a loop that can never complete
# on the default 900s budget. Scoped to the Kite step alone (Dhan's
# steps already complete in seconds) and generous on purpose: this is a
# background, once-the-marker-exists-never-this-slow-again job, not a
# repeating cost.
_PNL_SYNC_KITE_STEP_TIMEOUT_S = 2700


# 2026-12-11 — bounded same-day retry for the Kite step only (operator:
# "if it fails it should retry 5 times in 30 mins interval on the day"),
# added after this week's live investigation found the chronic 00:01-
# 00:40 UTC / 05:31-06:10 IST navigation-timeout pattern (see docs/reference/pnl-sync-kite-dhan.md's
# "Kite Console MTD marker stalled since 2026-12-03" entry) — a failure
# today means waiting until tomorrow's 05:30 IST run, with no same-day
# recovery. 5 TOTAL attempts (the first try + 4 retries), not 5 retries
# on top of the first (operator confirmed this reading). Dhan's two
# steps and `entry_baseline_reconcile` are NEVER retried or delayed by
# this loop — see `_daily_pnl_sync_cycle()`'s own structure below for why.
_PNL_SYNC_KITE_MAX_ATTEMPTS = 5


_PNL_SYNC_KITE_RETRY_INTERVAL_S = 30 * 60


async def _run_pnl_sync_step(
    label: str, argv: "list[str]", *, root, timeout_s: int = _PNL_SYNC_STEP_TIMEOUT_S,
) -> bool:
    """One subprocess step — launches `argv` (already including the
    venv python path), waits up to `timeout_s` (defaults to
    `_PNL_SYNC_STEP_TIMEOUT_S`), logs the outcome. Never raises — a
    launch failure, a timeout, or a non-zero exit are all logged
    (CRITICAL, so the existing ERROR_AGENT catch-all alert pipeline
    picks it up — see CLAUDE.md's alert-pipeline entries for why a bare
    `logger.critical` is the correct, minimal way to guarantee a failure
    here is never silent, with no account identity of its own to mask
    at this level).

    Returns `True` on a clean exit, `False` on a timeout, launch failure or
    non-zero exit (the Kite retry loop's success signal). A CancelledError
    kills and reaps the child, then propagates."""
    logger.info("[PNL-SYNC] %s: %s", label, " ".join(argv))
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=timeout_s,
            )
        except asyncio.CancelledError:
            await kill_and_reap(proc)  # shutdown/cancel must not orphan the child
            raise
        except asyncio.TimeoutError:
            await kill_and_reap(proc)  # reap, no zombie
            logger.critical(
                "[PNL-SYNC] %s timed out after %ds — killed",
                label, timeout_s,
            )
            return False
    except Exception as exc:
        logger.critical("[PNL-SYNC] %s failed to launch: %s", label, exc)
        return False

    if proc.returncode != 0:
        logger.critical(
            "[PNL-SYNC] %s exited %d — stderr: %s",
            label, proc.returncode, (stderr or b"").decode("utf-8", "replace")[:500],
        )
        return False

    logger.info("[PNL-SYNC] %s completed ok", label)
    return True


# Lookback window for the tradebook month-coverage gap check below.
# Bounded for query cost (daily_book is kept forever per CLAUDE.md's
# retention table) -- this is a FORWARD-LOOKING daily vigilance check,
# not a re-detection of the already-confirmed Jun-Aug 2026 historical
# gap (that one needs a manual operator backfill, out of scope for an
# automated check -- see `scripts/kite_console_pnl_sync.py --mode
# backfill`). ~8 months comfortably covers a missed cycle or two without
# scanning the account's entire multi-year history every single day.
_PNL_GAP_CHECK_LOOKBACK_DAYS = 240


# daily_book's own segment bucket ("equity" / "commodity", via
# `segment_for_exchange()`) -> the Kite Console sync script's own
# segment vocabulary ("derivatives" / "commodities") for the SAME
# F&O exchanges -- the two sides use genuinely different strings for
# the same real-world grouping (`daily_book.segment` vs
# `broker_pnl_history.segment`, a documented, deferred unification —
# see CLAUDE.md's exchange/country-code backlog), so this check buckets
# BOTH sides by EXCHANGE first and only maps to a label at the very end,
# rather than ever comparing the two tables' own segment strings
# directly.
_PNL_GAP_SYNC_SEGMENT_FOR_BUCKET: "dict[str, str]" = {
    "equity": "derivatives", "commodity": "commodities",
}


async def _pnl_gap_resolve_window(session) -> "tuple[date, date] | None":
    """`(check_start, check_end)` for `_check_tradebook_month_coverage_
    gap()`, or `None` when the check must be skipped entirely this run
    (no "synced through" marker yet, or a degenerate range). Split out
    of the main function purely to keep its own cyclomatic complexity
    under this project's CC gate -- see that function's own docstring
    for the full rationale behind every choice made here."""
    from datetime import timedelta as _td
    from backend.api.algo.entry_baseline_reconcile import (
        _tr_read_mtd_synced_through as _read_mtd_synced_through,
    )

    synced_through = await _read_mtd_synced_through(session)
    if synced_through is None:
        logger.info(
            "[PNL-GAP-CHECK] no kite_console_pnl_sync 'synced through' "
            "marker yet -- skipping this run entirely rather than "
            "trusting unsynced tradebook data"
        )
        return None

    today = timestamp_indian().date()
    check_end = min(today - _td(days=1), synced_through)
    check_start = check_end - _td(days=_PNL_GAP_CHECK_LOOKBACK_DAYS)
    if check_start > check_end:
        return None
    return check_start, check_end


async def _pnl_gap_kite_accounts(session) -> "list[str]":
    """Active Kite account codes (raw, unmasked), via the shared filter."""
    from backend.api.helpers.kite_accounts import active_kite_accounts
    return (await active_kite_accounts(session))[0]


async def _pnl_gap_active_months(
    session, kite_accounts: "list[str]", check_start: date, check_end: date,
) -> "dict[tuple[str, str], set[tuple[int, int]]]":
    """`(raw_account, bucket)` -> `{(year, month), ...}` for every month
    with a REAL day-over-day quantity change on an F&O `daily_book`
    position -- never a bare nonzero quantity (a carried position is
    nonzero on every day it is held, which would make every month it
    spans look "active" even with zero real trades that month)."""
    from sqlalchemy import select as _select
    from backend.api.models import DailyBook as _DailyBook
    from backend.shared.exchanges import FO_EXCHANGES as _FO_EXCHANGES
    from backend.shared.exchanges import segment_for_exchange as _segment_for_exchange

    db_rows = (await session.execute(
        _select(
            _DailyBook.account, _DailyBook.symbol, _DailyBook.exchange,
            _DailyBook.date, _DailyBook.qty,
        ).where(
            _DailyBook.account.in_(kite_accounts),
            _DailyBook.kind == "positions",
            _DailyBook.exchange.in_(list(_FO_EXCHANGES)),
            _DailyBook.date >= check_start,
            _DailyBook.date <= check_end,
        ).order_by(_DailyBook.account, _DailyBook.symbol, _DailyBook.date)
    )).all()

    active_months: "dict[tuple[str, str], set[tuple[int, int]]]" = {}
    prev_qty: "dict[tuple[str, str], int]" = {}
    last_seen: "dict[tuple[str, str], tuple[date, int, str]]" = {}
    for account, symbol, exchange, d, qty in db_rows:
        bucket = _segment_for_exchange(exchange)
        if bucket not in ("equity", "commodity"):
            continue
        key = (account, symbol)
        qty_int = int(qty or 0)
        if key in prev_qty:
            changed = prev_qty[key] != qty_int
        else:
            # First appearance after the window start: the position was
            # opened that day (a monthly contract opened and run to expiry
            # never shows a qty CHANGE, only an appearance + disappearance).
            changed = qty_int != 0 and d > check_start
        if changed:
            active_months.setdefault((account, bucket), set()).add((d.year, d.month))
        prev_qty[key] = qty_int
        last_seen[key] = (d, qty_int, bucket)
    # Expiry-disappearance: a symbol whose last row is still nonzero and
    # whose own (parsed) expiry falls inside the window after that last row
    # left the book at expiry -- activity in the expiry month. A symbol
    # that merely stops appearing with no expiry in-window (sparse
    # snapshots) is NOT counted.
    from backend.api.algo.derivatives import parse_tradingsymbol as _parse
    for (account, symbol), (d, qty_int, bucket) in last_seen.items():
        if qty_int == 0:
            continue
        parsed = _parse(symbol)
        exp = parsed.get("expiry") if parsed else None
        if exp is not None and d <= exp <= check_end and exp >= check_start:
            active_months.setdefault((account, bucket), set()).add((exp.year, exp.month))
    return active_months


async def _pnl_gap_tradebook_months(
    session, check_start: date, check_end: date,
) -> "dict[tuple[str, str], set[tuple[int, int]]]":
    """`(masked_account, sync_segment)` -> `{(year, month), ...}` for
    every month with ANY real `report_type='tradebook'` row, Kite only."""
    from sqlalchemy import select as _select
    from backend.api.models import BrokerPnlHistory as _BrokerPnlHistory

    tb_rows = (await session.execute(
        _select(
            _BrokerPnlHistory.account, _BrokerPnlHistory.segment,
            _BrokerPnlHistory.trade_date,
        ).where(
            _BrokerPnlHistory.broker == "kite",
            _BrokerPnlHistory.report_type == "tradebook",
            _BrokerPnlHistory.trade_date >= check_start,
            _BrokerPnlHistory.trade_date <= check_end,
        )
    )).all()
    tb_months: "dict[tuple[str, str], set[tuple[int, int]]]" = {}
    for masked_account, segment, trade_date in tb_rows:
        if trade_date is None:
            continue
        tb_months.setdefault((masked_account, segment), set()).add(
            (trade_date.year, trade_date.month)
        )
    return tb_months


def _pnl_gap_alert_one(masked: str, sync_segment: str, missing: "list[tuple[int, int]]") -> None:
    """Logs one CRITICAL for one (account, bucket) gap -- the SAME
    tagged-`extra` convention this file's other alert-worthy producers
    already use (see `_bg_watchdog_handle_no_failover`'s own
    `[TICKER-DEGRADED]` call for the precedent this mirrors)."""
    missing_labels = [f"{y:04d}-{m:02d}" for y, m in missing]
    msg = (
        f"{masked}/{sync_segment}: {len(missing_labels)} month(s) "
        f"with real F&O activity but ZERO tradebook rows: "
        f"{', '.join(missing_labels)} -- run a manual backfill "
        f"(scripts/kite_console_pnl_sync.py --mode backfill "
        f"--segment {sync_segment} --since {missing_labels[0]}-01)"
    )
    logger.critical(
        "[PNL-GAP-CHECK] %s", msg,
        extra={
            "tags": ["pnl", "alert"],
            "alert_event": "pnl_tradebook_month_gap",
            "title": "PnL tradebook month gap",
            "body": msg,
            "source_type": "process",
            "source_name": "PnL tradebook gap check",
        },
    )


def _pnl_gap_emit_alerts(
    kite_accounts: "list[str]",
    active_months: "dict[tuple[str, str], set[tuple[int, int]]]",
    tb_months: "dict[tuple[str, str], set[tuple[int, int]]]",
) -> None:
    """One CRITICAL per (account, bucket) whose active months are not
    fully covered by a real tradebook row. `daily_book.account` is raw;
    `broker_pnl_history.account` is masked -- only a REGISTERED
    account's mask is provably unique (`is_account_registered()`), so
    an unregistered account is skipped rather than risking a cross-
    account false match/miss."""
    from backend.shared.helpers.utils import mask_account as _mask_account
    from backend.shared.helpers.utils import is_account_registered as _is_account_registered

    for account in kite_accounts:
        if not _is_account_registered(account):
            continue
        masked = _mask_account(account)
        for bucket in ("equity", "commodity"):
            active = active_months.get((account, bucket))
            if not active:
                continue
            sync_segment = _PNL_GAP_SYNC_SEGMENT_FOR_BUCKET[bucket]
            covered = tb_months.get((masked, sync_segment), set())
            missing = sorted(active - covered)
            if missing:
                _pnl_gap_alert_one(masked, sync_segment, missing)


async def _check_tradebook_month_coverage_gap() -> None:
    """Compares, per active Kite account and F&O bucket (the equity-
    segment F&O exchanges NFO/BFO/CDS/BCD vs the commodity-segment
    MCX/NCO), the set of calendar months where `daily_book` shows a
    REAL day-over-day QUANTITY CHANGE for an F&O position against the
    set of months `broker_pnl_history` has ANY real tradebook row for
    that account+bucket. See `_pnl_gap_emit_alerts()` for the alert
    itself.

    Added 2026-12-13 after a CONFIRMED real incident: Kite's commodities
    tradebook had a silent 3-month hole (Jun/Jul/Aug 2026, both live
    accounts) that NOTHING in the automated pipeline detected — found
    only via a manual live-DB audit. This check exists so a FUTURE
    multi-month hole of this class is caught automatically going
    forward; it does not re-detect or backfill the already-confirmed
    historical gap (that needs a manual, operator-run
    `scripts/kite_console_pnl_sync.py --mode backfill`).

    Scoped to Kite only (same scope `entry_baseline_reconcile.py`
    already uses — Dhan's `historical_data()` is unwired and Groww has
    no tradebook rows). Only checks months fully covered by the Kite
    Console sync's own "synced through" MTD marker, read via the SAME
    direct settings-table SELECT `entry_baseline_reconcile.py` already
    uses (never `settings.get_string()`'s in-process cache, which can
    be stale relative to that script's own separate-OS-subprocess
    writes) -- see `_pnl_gap_resolve_window()`. A missing marker skips
    the WHOLE check, never a guessed upper bound.

    Best-effort, never raises to its caller — this is a daily health
    check, not a correctness gate for anything downstream. Will keep
    re-firing once per day until the confirmed historical gap is
    actually backfilled by the operator; that is intentional, not a
    bug in this check."""
    from backend.api.database import async_session as _async_session

    try:
        async with _async_session() as session:
            window = await _pnl_gap_resolve_window(session)
            if window is None:
                return
            check_start, check_end = window

            kite_accounts = await _pnl_gap_kite_accounts(session)
            if not kite_accounts:
                return

            active_months = await _pnl_gap_active_months(
                session, kite_accounts, check_start, check_end,
            )
            if not active_months:
                return

            tb_months = await _pnl_gap_tradebook_months(session, check_start, check_end)
            _pnl_gap_emit_alerts(kite_accounts, active_months, tb_months)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[PNL-GAP-CHECK] run failed: {exc}")


# 2026-12-16 audit -- restart-resume marker + staleness watchdog.
# The same-day Kite retry loop lives in one in-memory asyncio task: a
# `ramboq_api` restart (deploy) while it sleeps loses every remaining
# attempt, and the holiday-refresh marker is already "done" so nothing
# re-spawns it until tomorrow. The cycle now stamps its own marker when it
# FINISHES (success, retries exhausted, or day-rollover give-up); a boot
# that finds the 05:30 wake-up done but this marker behind re-spawns it.
_PNL_SYNC_CYCLE_MARKER_KEY = "task_markers.pnl_sync_cycle_done_date"


# The MTD "synced through" marker trails the last completed trading
# session by this many WEEKDAYS or more -> CRITICAL. 1-2 is a normal
# missed morning or two; 3+ means sessions were never confirmed. (The
# 2026-12-03 -> 12-11 stall ran six weekdays with only per-run failure
# lines.) Weekdays, not calendar days, so a Friday marker checked on a
# Monday is lag 1, not 3. Exchange holidays are not subtracted (a rare
# over-count, never an under-count).
_PNL_SYNC_STALE_DAYS = 3


def _weekdays_after(a: date, b: date) -> int:
    """Count of Mon-Fri days in the half-open span (a, b]."""
    n, d = 0, a
    while d < b:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def _pnl_sync_needs_resume(
    now_ist: datetime, hr_marker: "date | None", cycle_marker: "date | None",
    target_time: dtime,
) -> bool:
    """Startup predicate: today's wake-up ran but the cycle never recorded
    finishing -> this boot interrupted it. Never resumes without a cycle
    marker, nor at/after `PNL_SYNC_RESUME_DEADLINE` (same-IST-day bound)."""
    today = now_ist.date()
    return (
        cycle_marker is not None and cycle_marker != today
        and hr_marker == today and target_time <= now_ist.time() < PNL_SYNC_RESUME_DEADLINE
    )


async def _check_pnl_sync_staleness() -> None:
    """CRITICAL when the Kite MTD marker trails the last completed trading
    session by `_PNL_SYNC_STALE_DAYS`+ days. Never raises."""
    try:
        from backend.api.database import async_session as _async_session
        from backend.api.algo.entry_baseline_reconcile import _tr_read_mtd_synced_through
        from backend.api.routes.brokers import _last_completed_trading_session_date
        async with _async_session() as session:
            synced = await _tr_read_mtd_synced_through(session)
        if synced is None:
            return
        expected = await _last_completed_trading_session_date(timestamp_indian())
        lag = _weekdays_after(synced, expected)
        if lag < _PNL_SYNC_STALE_DAYS:
            return
        msg = (
            f"Kite Console sync marker is at {synced} but the last completed "
            f"trading session is {expected} ({lag} trading days behind) -- P&L, "
            f"tradebook and ledger are not refreshing; check the "
            f"[PNL-SYNC]/[KITE-CONSOLE-SYNC] log lines"
        )
        logger.critical(
            "[PNL-SYNC] %s", msg,
            extra={
                "tags": ["pnl", "alert"], "alert_event": "pnl_sync_stale",
                "title": "PnL sync stale", "body": msg,
                "source_type": "process", "source_name": "PnL sync freshness",
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[PNL-SYNC] staleness check failed: {exc}")


async def _pnl_sync_finish(cycle_date: date) -> None:
    """Cycle epilogue (every normal exit): staleness watchdog, then the
    done-marker. Not in a `finally` -- a CancelledError on shutdown must
    leave the marker unwritten so the next boot resumes."""
    await _check_pnl_sync_staleness()
    try:
        from backend.shared.helpers.settings import set_string
        await set_string(
            _PNL_SYNC_CYCLE_MARKER_KEY, cycle_date.isoformat(),
            category="task_markers",
            description="Last IST date the daily Kite/Dhan pnl-sync cycle finished "
                        "(restart-resume marker).",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[PNL-SYNC] could not write cycle marker: {exc}")


async def _pnl_sync_resume_after_restart(
    now_ist: datetime, hr_marker: "date | None", target_time: dtime,
) -> bool:
    """Startup hook: re-spawn an interrupted cycle. Returns True if spawned."""
    from backend.shared.helpers.settings import get_string
    raw = get_string(_PNL_SYNC_CYCLE_MARKER_KEY, "")
    try:
        cycle_marker = date.fromisoformat(raw) if raw else None
    except ValueError:
        cycle_marker = None
    if not _pnl_sync_needs_resume(now_ist, hr_marker, cycle_marker, target_time):
        return False
    logger.warning(
        "[PNL-SYNC] previous cycle never finished today (last finished %s) -- "
        "resuming after restart", cycle_marker,
    )
    _spawn_daily_pnl_sync()
    return True


async def _daily_pnl_sync_cycle() -> None:
    """The steps, in order, each independent: Kite console sync (P&L +
    tradebook + ledger), in-process entry-baseline reconcile, the tradebook
    month-coverage gap check, Dhan sync + Dhan derive-pnl, then a bounded
    Kite retry loop on failure. See the
    module comment above for why subprocess (never in-process import) and
    why one step's failure never blocks the next.

    2026-12-11 — the Kite step (P&L + tradebook + ledger) gets a bounded
    same-day retry on failure (see `_PNL_SYNC_KITE_MAX_ATTEMPTS`'s own
    comment for why). The retry loop runs LAST, after `entry_baseline_
    reconcile` and both Dhan steps, so a slow multi-hour Kite retry
    sequence (worst case: 5 attempts × up to `_PNL_SYNC_KITE_STEP_
    TIMEOUT_S` each, plus 4 × 30-min sleeps ⇒ several hours) never
    delays Dhan's own reliable, fast sync behind it — preserving this
    cycle's existing "one step's failure never blocks the next"
    invariant. `entry_baseline_reconcile` is self-gated on the MTD
    "synced through" marker, so calling it once before the retry loop
    (when the Kite step may have just failed) safely no-ops, and calling
    it again after a late retry succeeds correctly picks up what that
    retry just unblocked."""
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent.parent.parent
    venv_py = root / "venv" / "bin" / "python"
    python = str(venv_py) if venv_py.exists() else "python"

    cycle_start_date = timestamp_indian().date()
    kite_label = "kite sync (P&L + tradebook + ledger)"
    kite_argv = [python, "-m", "scripts.kite_console_pnl_sync", "--mode", "sync"]

    kite_ok = await _run_pnl_sync_step(
        kite_label, kite_argv, root=root, timeout_s=_PNL_SYNC_KITE_STEP_TIMEOUT_S,
    )

    async def _run_baseline_reconcile() -> None:
        # entry_baseline_reconcile — runs IN-PROCESS (never a subprocess;
        # see that module's own docstring for why). Independently
        # wrapped — its own internal try/except never raises, this outer
        # one is pure defense in depth, matching every other step in this
        # cycle's "one step's failure never blocks the next" rule.
        try:
            from backend.api.algo.entry_baseline_reconcile import run_entry_baseline_reconciliation
            await run_entry_baseline_reconciliation()
        except Exception as exc:
            logger.critical(f"[PNL-SYNC] entry-baseline reconciliation crashed: {exc}")

    await _run_baseline_reconcile()

    # 2026-12-13 — automated gap-check for a confirmed real incident
    # (Kite commodities tradebook had a silent 3-month hole, Jun-Aug
    # 2026, both live accounts — caught only by a manual live-DB audit).
    # `_check_tradebook_month_coverage_gap()` has its own internal
    # try/except (never raises); this outer one is pure defense in
    # depth, matching `_run_baseline_reconcile()`'s own posture just
    # above — a crash here must never block the Dhan steps that follow.
    try:
        await _check_tradebook_month_coverage_gap()
    except Exception as exc:
        logger.critical(f"[PNL-SYNC] tradebook month-coverage gap check crashed: {exc}")

    # Ordered list, not two hardcoded calls — adding a future Groww
    # sync script (operator: "in future for Groww too") is a one-line
    # addition here once that script exists, not a redesign. Dhan's own
    # steps never wait on the Kite retry loop below.
    steps = [
        ("dhan sync (tradebook + ledger, incremental default)",
         [python, "-m", "scripts.dhan_pnl_sync"],
         _PNL_SYNC_STEP_TIMEOUT_S),
        ("dhan derive-pnl (FIFO P&L from the tradebook just synced)",
         [python, "-m", "scripts.dhan_pnl_sync", "--mode", "derive-pnl", "--write"],
         _PNL_SYNC_STEP_TIMEOUT_S),
    ]
    steps = steps if broker_refresh_due(cycle_start_date) else []   # no close reset on a weekend/holiday
    for label, argv, timeout_s in steps:
        await _run_pnl_sync_step(label, argv, root=root, timeout_s=timeout_s)

    if kite_ok:
        await _pnl_sync_finish(cycle_start_date)
        return

    # Kite-step retry loop — only reached when attempt 1 (above) failed.
    for attempt in range(2, _PNL_SYNC_KITE_MAX_ATTEMPTS + 1):
        if timestamp_indian().date() != cycle_start_date:
            logger.warning(
                "[PNL-SYNC] kite retry would cross into a new IST day — "
                "giving up for today (%d/%d attempts used)",
                attempt - 1, _PNL_SYNC_KITE_MAX_ATTEMPTS,
            )
            await _pnl_sync_finish(cycle_start_date)
            return
        logger.warning(
            "[PNL-SYNC] kite sync attempt %d/%d failed — retrying in %d min",
            attempt - 1, _PNL_SYNC_KITE_MAX_ATTEMPTS, _PNL_SYNC_KITE_RETRY_INTERVAL_S // 60,
        )
        await asyncio.sleep(_PNL_SYNC_KITE_RETRY_INTERVAL_S)
        kite_ok = await _run_pnl_sync_step(
            kite_label, kite_argv, root=root, timeout_s=_PNL_SYNC_KITE_STEP_TIMEOUT_S,
        )
        if kite_ok:
            break

    if not kite_ok:
        logger.critical(
            "[PNL-SYNC] kite sync failed after %d attempts today — "
            "giving up until tomorrow's 05:30 IST run", _PNL_SYNC_KITE_MAX_ATTEMPTS,
        )
        await _pnl_sync_finish(cycle_start_date)
        return

    # Eventual retry success — re-run the baseline reconcile (idempotent,
    # marker-gated) so it picks up what the retry just unblocked. Dhan's
    # own steps are NOT re-run here; they already ran above and don't
    # depend on the Kite step's own timing.
    await _run_baseline_reconcile()
    await _pnl_sync_finish(cycle_start_date)


def _spawn_daily_pnl_sync() -> None:
    """Fire-and-forget spawn of `_daily_pnl_sync_cycle`, guarded against
    double-spawn — byte-identical shape to `_spawn_daily_content_refresh`
    above. Prod-only; see the module comment for why."""
    from backend.shared.helpers.utils import is_prod_branch

    if not is_prod_branch():
        return
    if cycle_done_on(timestamp_indian().date()):
        logger.info("[PNL-SYNC] cycle already finished today — skip spawn")
        return

    global _PNL_SYNC_TASK
    if _PNL_SYNC_TASK is not None and not _PNL_SYNC_TASK.done():
        logger.info("[PNL-SYNC] cycle already in flight — skip spawn")
        return

    async def _guarded() -> None:
        try:
            await run_after_session_roll(_daily_pnl_sync_cycle, timestamp_indian)
        except Exception as e:
            logger.error(f"[PNL-SYNC] cycle crashed: {e}")

    _PNL_SYNC_TASK = asyncio.create_task(_guarded())
