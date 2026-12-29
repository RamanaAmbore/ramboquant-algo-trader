"""Tasks of stage "0200-all-maint" (#136): the nightly housekeeping that each had its own
sleep loop. Bodies are the existing functions of `background_tasks`; they raise on failure,
so the run record shows it and the cycle retries.

The tasks are independent (no `needs` / `after`): one failing or waiting task never holds
another. `_after(n)` keeps the old order and clock times (n minutes after 02:00); a restart
that missed them runs them at once. Every purge deletes by a date condition, so a day that
was missed altogether is covered by the next pass.

Every task has a time limit (#143): a hung one would hold one of the run slots for good.
A cut is alerted as running too long and retried like a failure."""
from __future__ import annotations

from backend.api.algo.market_cycle_stages import CYCLE, maint
from backend.api.algo.market_cycle_types import ALWAYS, EVERY_DAY, Ctx, next_day, offset
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.settings_registry import (
    USES_APP_MESSAGES_PRUNE, USES_HEDGE_REGRESSION, USES_MCP_AUDIT_CLEANUP,
    USES_MONTHLY_STATEMENT, USES_PERF_SNAPSHOT, USES_PURGE_ADMIN_EMAIL, USES_PURGE_AUDIT_LOG,
    USES_PURGE_IMPERSONATION, USES_PURGE_PERF, USES_PURGE_PERSISTENCE, USES_PURGE_VISITOR_LOG,
    USES_SIM_CLEANUP)

_MORNING = next_day(CYCLE.at(lambda: _mt.SESSION_RESET))
LIMIT_S = 900                  # purges and other short DB work
LONG_LIMIT_S = 3600            # sends / broker calls / subprocesses with their own timeouts


def _after(minutes: int):
    return offset(maint.at, lambda: minutes)


def _task(key: str, minutes: int, uses: tuple, **overrides):
    overrides.setdefault("limit_s", LIMIT_S)
    return maint.task(key, days=EVERY_DAY, catchup=ALWAYS, uses=uses, at=_after(minutes),
                      **overrides)


def _bt(module: str):
    import importlib
    return importlib.import_module(f"backend.api.background_tasks.{module}")


async def _engine_active(ctx: Ctx) -> bool:
    """The old post-market cron did nothing while a dev engine sat idle."""
    from backend.shared.helpers.utils import is_engine_idle
    return not is_engine_idle()


@_task("monthly_statement", 0, USES_MONTHLY_STATEMENT, gate=_engine_active,
       limit_s=LONG_LIMIT_S)
async def monthly_statement(ctx: Ctx) -> None:
    """The prior calendar month of the wall clock; one row per LP makes a re-run safe."""
    state: dict = {}
    await _bt("post_market")._run_monthly_statement_once(state)
    if "monthly_done" not in state:
        raise RuntimeError("monthly statement pass did not finish")


@_task("app_messages_prune", 30, USES_APP_MESSAGES_PRUNE, gate=_engine_active)
async def app_messages_prune(ctx: Ctx) -> None:
    await _bt("post_market")._prune_app_messages_once()


@_task("hedge_proxy_regression", 30, USES_HEDGE_REGRESSION, limit_s=LONG_LIMIT_S)
async def hedge_proxy_regression(ctx: Ctx) -> None:
    await _bt("data_refresh")._hedge_proxy_regression_once()


@_task("sim_cleanup", 60, USES_SIM_CLEANUP)
async def sim_cleanup(ctx: Ctx) -> None:
    await _bt("ops_tasks")._sim_cleanup_once()


@_task("purge_persistence", 70, USES_PURGE_PERSISTENCE)
async def purge_persistence(ctx: Ctx) -> None:
    await _bt("retention")._purge_persistence_caches_once()


@_task("mcp_audit_cleanup", 75, USES_MCP_AUDIT_CLEANUP)
async def mcp_audit_cleanup(ctx: Ctx) -> None:
    await _bt("ops_tasks")._mcp_audit_cleanup_once()


@_task("purge_audit_log", 80, USES_PURGE_AUDIT_LOG)
async def purge_audit_log(ctx: Ctx) -> None:
    await _bt("retention")._purge_audit_log_once()


@_task("purge_visitor_log", 85, USES_PURGE_VISITOR_LOG)
async def purge_visitor_log(ctx: Ctx) -> None:
    await _bt("retention")._purge_visitor_log_once()


@_task("purge_impersonation_events", 90, USES_PURGE_IMPERSONATION)
async def purge_impersonation_events(ctx: Ctx) -> None:
    await _bt("retention")._purge_impersonation_events_once()


@_task("purge_admin_email_events", 95, USES_PURGE_ADMIN_EMAIL)
async def purge_admin_email_events(ctx: Ctx) -> None:
    await _bt("retention")._purge_admin_email_events_once()


async def _news_purge_done(d) -> bool:
    from backend.api.routes.news import _news_retention_purge_needed
    return not await _news_retention_purge_needed()


@_task("purge_sparkline_rows", 100, ())
async def purge_sparkline_rows(ctx: Ctx) -> None:
    await _bt("retention")._purge_sparkline_rows_once(ctx.cycle_date)


# its own yearly marker is the evidence, so a swallowed failure leaves the task open
@_task("news_retention_purge", 105, (), done=_news_purge_done, prod_only=True)
async def news_retention_purge(ctx: Ctx) -> None:
    await _bt("market_content")._dc_retention_purge_step()


@_task("market_cycle_prune", 110, ())
async def market_cycle_prune(ctx: Ctx) -> None:
    await _bt("retention")._purge_market_cycle_runs_once(CYCLE.code, ctx.cycle_date)


# Runs radon and optionally Playwright: caught up only until the next morning's reset,
# never during market hours.
@_task("perf_snapshot", 120, USES_PERF_SNAPSHOT, until=_MORNING, limit_s=LONG_LIMIT_S)
async def perf_snapshot(ctx: Ctx) -> None:
    await _bt("perf_snapshot")._perf_snapshot_once()


@_task("purge_perf_snapshots", 125, USES_PURGE_PERF)
async def purge_perf_snapshots(ctx: Ctx) -> None:
    await _bt("perf_snapshot")._purge_perf_snapshots_once()
