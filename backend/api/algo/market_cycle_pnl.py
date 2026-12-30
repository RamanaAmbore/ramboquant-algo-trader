"""Tasks of the daily P&L sync chain (#138), in stage "0800-all-open" (NSE market days,
prod only):

    prev_close_marker -> pnl_kite
                      -> pnl_dhan -> pnl_dhan_derive
    entry_baseline, tradebook_gap_check and trade_fill_reconcile after pnl_kite;
    pnl_sync_done after pnl_kite and pnl_dhan

Bodies are the existing functions of `background_tasks.pnl_sync` (one subprocess per
source) and `entry_baseline_reconcile`. Nothing starts before the 08:00 marker: until
then the positions Day P&L still carries yesterday's realized profit, and importing it
into realized P&L (NAV) would count it twice.

The run record is the only record of what ran: a Kite Console login that used all its
attempts stays failed across restarts. No `done` probe: the sync scripts read their own
"synced through" markers from the database and exit before any login when nothing is due.
The source tasks are not started after `PNL_SYNC_RESUME_DEADLINE`."""
from __future__ import annotations

from backend.api.algo.market_cycle_stages import CYCLE, NSE_OPEN, all_open
from backend.api.algo.market_cycle_types import ALWAYS, EVERY_DAY, FIVE_TRIES, ONCE, Ctx
from backend.api.background_tasks.pnl_sync_guard import PNL_SYNC_RESUME_DEADLINE

# over each step's own subprocess timeout (2700 s Kite, 900 s Dhan), which kills and logs first
KITE_LIMIT_S = 3000
STEP_LIMIT_S = 1200
BASELINE_LIMIT_S = 1800          # in-process broker history backfill
CHECK_LIMIT_S = 900

_DEADLINE = CYCLE.at(lambda: PNL_SYNC_RESUME_DEADLINE)


def _ps():
    from backend.api.background_tasks import pnl_sync
    return pnl_sync


def _task(key: str, catchup, limit_s: int, *, needs: tuple = ("prev_close_marker",),
          **overrides):
    return all_open.task(key, days=NSE_OPEN, catchup=catchup, uses=(), needs=needs,
                         limit_s=limit_s, prod_only=True, **overrides)


async def _never_started(row, rows, now) -> bool:
    """Kite: a sync that never started raises no alert, as before (a day without the
    marker, or a first start after the deadline: the marker's own alert and the staleness
    watchdog cover it). Exhausted attempts alert."""
    return row.last_started_at is None


_STEP_FAILED = "failed (see the [PNL-SYNC] log line)"


async def _alerted_by_the_step(row, rows, now) -> bool:
    """Dhan: a step that reported its failure has already logged its own CRITICAL, and a
    sync that never started is quiet. Anything else (interrupted, orphaned, cut) alerts."""
    return row.last_started_at is None or _STEP_FAILED in (row.last_error or "")


def _check(ok: bool, what: str) -> None:
    if not ok:
        raise RuntimeError(f"{what} {_STEP_FAILED}")


@_task("pnl_kite", FIVE_TRIES, KITE_LIMIT_S, until=_DEADLINE, covered=_never_started)
async def pnl_kite(ctx: Ctx) -> None:
    _check(await _ps()._run_kite_sync_step(), "kite sync")


# `after`, not `needs`: a Kite run with only pnl-report failures exits non-zero but still
# advances the tradebook marker, which this body reads and gates itself on
@_task("entry_baseline", ONCE, BASELINE_LIMIT_S, after=("pnl_kite",))
async def entry_baseline(ctx: Ctx) -> None:
    from backend.api.algo.entry_baseline_reconcile import run_entry_baseline_reconciliation
    await run_entry_baseline_reconciliation()


@_task("pnl_dhan", ONCE, STEP_LIMIT_S, until=_DEADLINE, covered=_alerted_by_the_step)
async def pnl_dhan(ctx: Ctx) -> None:
    _check(await _ps()._run_dhan_sync_step(), "dhan sync")


@_task("pnl_dhan_derive", ONCE, STEP_LIMIT_S, needs=("pnl_dhan",),
       covered=_alerted_by_the_step)
async def pnl_dhan_derive(ctx: Ctx) -> None:
    _check(await _ps()._run_dhan_derive_step(), "dhan derive-pnl")


# `after`, not `needs`: both run when Kite failed (the staleness CRITICAL must still fire)
@_task("tradebook_gap_check", ONCE, CHECK_LIMIT_S, after=("pnl_kite",))
async def tradebook_gap_check(ctx: Ctx) -> None:
    await _ps()._check_tradebook_month_coverage_gap()


@_task("pnl_sync_done", ONCE, CHECK_LIMIT_S, after=("pnl_kite", "pnl_dhan"))
async def pnl_sync_done(ctx: Ctx) -> None:
    await _ps()._check_pnl_sync_staleness()


async def _engine_on(ctx: Ctx) -> bool:
    from backend.shared.helpers.utils import is_engine_idle
    return not is_engine_idle()


async def _quiet(row, rows, now) -> bool:
    return True      # the reconcile logs its own failures; it never raised an alert


# every day (a manual Console sync on a closed day is picked up the next morning);
# `after`: a failed Kite run can still have advanced the tradebook marker
@all_open.task("trade_fill_reconcile", days=EVERY_DAY, catchup=ALWAYS, uses=(),
               after=("pnl_kite",), gate=_engine_on, covered=_quiet,
               limit_s=CHECK_LIMIT_S, prod_only=True)
async def trade_fill_reconcile(ctx: Ctx) -> None:
    from backend.api.algo import trade_fill_reconcile as rec
    await rec.reconcile_if_due()
    if await rec.reconcile_pending():     # failed, or an account could not be read
        raise RuntimeError("trade_fills reconcile still due (see [TRADE-FILLS-RECONCILE])")
