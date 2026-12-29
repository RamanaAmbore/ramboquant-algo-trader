"""pnl_sync: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
from datetime import date, timedelta
from pathlib import Path
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.api.background_tasks._common import logger
from backend.api.background_tasks.pnl_sync_guard import kill_and_reap


# ═════════════════════════════════════════════════════════════════════════
#  Daily P&L/tradebook/ledger incremental sync (2026-12-01)
# ═════════════════════════════════════════════════════════════════════════
#
# Run by the market cycle (`algo/market_cycle_pnl`, stage 0800-all-open), after the
# 08:00 previous-close marker, on NSE market days.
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
# Prod-only: both scripts hit real, shared-budget external resources (a Kite
# Console browser session, Dhan's REST API) for the same broker accounts in every
# environment, so dev never runs them; a manual run against dev is unaffected.
#
# Each step reconciles against `daily_book` and alerts on a genuine disagreement
# inside the script itself; this wrapper only launches it, bounds it, and makes
# sure a launch failure or timeout (which the script cannot report) is never silent.

# Generous but bounded — a real Kite Console Playwright session across
# several accounts can legitimately take minutes; this runs once a day in
# the background, never time-critical to the second.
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
    non-zero exit (the task's success signal). A CancelledError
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


# One step per source. A future Groww sync script adds one here and a task in
# `algo/market_cycle_pnl`.
_ROOT = Path(__file__).resolve().parent.parent.parent.parent


def _python() -> str:
    venv_py = _ROOT / "venv" / "bin" / "python"
    return str(venv_py) if venv_py.exists() else "python"


async def _run_kite_sync_step() -> bool:
    return await _run_pnl_sync_step(
        "kite sync (P&L + tradebook + ledger)",
        [_python(), "-m", "scripts.kite_console_pnl_sync", "--mode", "sync"],
        root=_ROOT, timeout_s=_PNL_SYNC_KITE_STEP_TIMEOUT_S,
    )


async def _run_dhan_sync_step() -> bool:
    return await _run_pnl_sync_step(
        "dhan sync (tradebook + ledger, incremental default)",
        [_python(), "-m", "scripts.dhan_pnl_sync"],
        root=_ROOT, timeout_s=_PNL_SYNC_STEP_TIMEOUT_S,
    )


async def _run_dhan_derive_step() -> bool:
    return await _run_pnl_sync_step(
        "dhan derive-pnl (FIFO P&L from the tradebook just synced)",
        [_python(), "-m", "scripts.dhan_pnl_sync", "--mode", "derive-pnl", "--write"],
        root=_ROOT, timeout_s=_PNL_SYNC_STEP_TIMEOUT_S,
    )
