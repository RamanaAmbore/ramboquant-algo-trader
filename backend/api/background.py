"""
Litestar-integrated background scheduler.

Runs entirely inside the Litestar event loop — no ARQ, no Redis required.
Blocking broker API calls are offloaded to a ThreadPoolExecutor so they
never stall the async event loop.

Two tasks are started on Litestar startup:
  1. _task_performance — refresh holdings/positions/funds every N minutes during market hours,
                         fire loss alerts. The open-market summary is permanently disabled
                         (2026-10-28 operator instruction: "market open summary is not
                         required as alert. market close is enough") —
                         _perf_send_open_summaries is still called every cycle but is a
                         no-op. The market-closure (close) report is sent separately, once
                         daily after MCX settles, by _run_close_once (see
                         _task_post_market_cron), and only on a confirmed MCX trading day.
  2. _task_market      — hydrate market cache from DB at startup (whatever
                         row exists, regardless of age — never blocks a
                         visitor on a live Gemini call). The daily proactive
                         refresh itself no longer runs on its own clock —
                         see _daily_content_refresh_cycle, spawned from the
                         same 05:30 IST wake-up as _task_holiday_refresh.

All tasks are cancelled cleanly on Litestar shutdown.

Module layout (2026-12 split, zero behaviour change): the task bodies live in
``backend/api/background_tasks/`` -- one module per task family -- and this
module is the facade. It re-exports EVERY name the single-file module used to
define, owns ``_supervised`` / ``on_startup`` / ``on_shutdown``, and installs a
module class (bottom of file) so ``mock.patch`` / ``monkeypatch`` / plain
attribute writes on ``backend.api.background`` reach the module whose function
bodies actually look the name up, and so rebindable module state
(``_DAILY_CONTENT_TASK``, ``_snapshot_fired_today`` ...) is always read from and
written to its single owning module.
"""

import asyncio
import time as _time
from backend.api.cache import peek as _cache_peek_chain
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, time as dtime, timezone
from typing import Optional
import pandas as pd
from backend.api.database import async_session
from backend.api.helpers import exchange_clock
from backend.api.helpers.exchange_clock import is_trading_day_today, sessions_with_snapshot_time_now
from backend.api.algo.daily_snapshot import fix_daily_book_prev_close
from backend.brokers.client import is_cutover_on
from backend.shared.helpers.date_time_utils import (
    timestamp_indian, is_market_open, timestamp_display, is_trading_day,
)
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.settings import get_int
from backend.shared.helpers.utils import config, get_nearest_time, get_cycle_date
import re as _re_module

import sys
import types

# Module aliases for the modules that own rebindable state (see _STATE_OWNER).
from backend.api.background_tasks import _common as _bt_common
from backend.api.background_tasks import perf_refresh as _bt_perf_refresh
from backend.api.background_tasks import post_market as _bt_post_market
from backend.api.background_tasks import session_cycle as _bt_session_cycle
from backend.api.background_tasks import market_status as _bt_market_status
from backend.api.background_tasks import broker_fetch as _bt_broker_fetch
from backend.api.background_tasks import market_content as _bt_market_content
from backend.api.background_tasks import pnl_sync as _bt_pnl_sync
from backend.api.background_tasks import data_refresh as _bt_data_refresh
from backend.api.background_tasks import ops_tasks as _bt_ops_tasks
from backend.api.background_tasks import order_tasks as _bt_order_tasks
from backend.api.background_tasks import warm_tasks as _bt_warm_tasks
from backend.api.background_tasks import ticker_watchdog as _bt_ticker_watchdog
from backend.api.background_tasks import retention as _bt_retention
from backend.api.background_tasks import lifecycle as _bt_lifecycle
from backend.api.background_tasks import perf_snapshot as _bt_perf_snapshot

from backend.api.background_tasks._common import logger, _executor, _run  # noqa: F401
from backend.api.background_tasks.market_status import (  # noqa: F401
    _get_segments, _yaml_segment_for_gate, _default_seg_state, _fetch_special_sessions_safe,
    _market_status_resolve_lock, _msc_marker_date, _msc_mark_done,
    _resolve_segment_status_today, _resolve_market_status_today, is_segment_open_cached,
    is_any_segment_open_cached,
)
from backend.api.background_tasks.broker_fetch import (  # noqa: F401
    _fetch_margins_direct, _bg_holdings_add_pct, _fetch_holdings_direct,
    _rebuild_holdings_summary, _rebuild_positions_summary, _account_margin_base,
    _apply_positions_margin_pct, _fetch_positions_direct, _fetch_settlement_closes,
    _bg_build_underlying_keys, _bg_extract_ltp_from_resp, _resolve_spot_prices,
)
from backend.api.background_tasks.market_content import (  # noqa: F401
    _load_market_from_db, _market_needs_refresh_today, _save_market_to_db, _save_market_row,
    _market_row_today_info, _DIGEST_INDICES, _digest_one_index, _digest_movers,
    _digest_headlines, _market_digest_inputs, _market_backup_context,
    _publish_market_digest, run_admin_market_refresh_attempt, _task_market,
    _daily_content_generation_enabled, _spawn_daily_content_refresh,
    _startup_spawn_window_open,
    _perform_market_refresh_once, _perform_news_refresh_once, _outlook_needs_refresh_today,
    _load_outlook_from_db, _save_outlook_to_db, _save_outlook_row,
    _todays_market_report_content, _perform_outlook_refresh_once,
    _attempt_outlook_refresh_if_ready, _GIVEUP_MARKER_KEY, _QUOTA_BLOCK_MARKER_KEY,
    _daily_content_quota_blocked_today, _daily_content_note_quota_failure,
    _GENAI_CAUSE_TEXT, _daily_content_last_success_dates,
    _build_daily_content_giveup_message, _daily_content_giveup_alert,
    _daily_content_refresh_cycle, _dc_market_step, _dc_market_digest_only, _dc_news_step,
    _dc_retention_purge_step, _dc_giveup, _task_news_keepwarm, _news_keepwarm_once,
)
from backend.api.background_tasks.pnl_sync import (  # noqa: F401
    _PNL_SYNC_STEP_TIMEOUT_S, _PNL_SYNC_KITE_STEP_TIMEOUT_S, _PNL_SYNC_KITE_MAX_ATTEMPTS,
    _PNL_SYNC_KITE_RETRY_INTERVAL_S, _run_pnl_sync_step, _PNL_GAP_CHECK_LOOKBACK_DAYS,
    _PNL_GAP_SYNC_SEGMENT_FOR_BUCKET, _pnl_gap_resolve_window, _pnl_gap_kite_accounts,
    _pnl_gap_active_months, _pnl_gap_tradebook_months, _pnl_gap_alert_one,
    _pnl_gap_emit_alerts, _check_tradebook_month_coverage_gap, _PNL_SYNC_CYCLE_MARKER_KEY,
    _PNL_SYNC_STALE_DAYS, _weekdays_after, _pnl_sync_needs_resume,
    _check_pnl_sync_staleness, _pnl_sync_finish, _pnl_sync_resume_after_restart,
    _daily_pnl_sync_cycle, _spawn_daily_pnl_sync,
)
from backend.api.background_tasks.perf_refresh import (  # noqa: F401
    kick_performance, _perf_probe_open_segments, _perf_fetch_all_broker_data,
    _bg_total_field, _perf_extract_total_pnl_fields, _perf_append_intraday_equity,
    _perf_send_open_summaries, _perf_fetch_orders_rows,
    _collect_quote_symbols_from_conditions, _perf_build_quote_rows,
    _conditions_reference_watchlist_scope, _fetch_watchlist_rows_raw,
    _perf_fetch_watchlist_rows, _SYMBOLS_PINNED_WATCHLIST_NAME,
    _collect_symbols_kinds_from_conditions, _symbols_rows_from_watchlist_raw,
    _symbols_rows_from_movers, _perf_build_symbols_rows, _broadcast_mcx_ce_pe_group_columns,
    _perf_run_agent_engine, _perf_collect_book_pairs, _bg_resolve_tokens_chunked,
    _subscribe_mcx_real_anchor_contracts, _add_mcx_spot_anchors, _add_nfo_spot_anchors,
    _perf_subscribe_book_symbols, _bg_warm_holiday_cache, _bg_is_sim_active,
    _compute_lkg_stale_pairs, _lkg_group_row, _funds_row_to_margins_dict,
    _preload_db_lkg_cache, _task_performance,
)
from backend.api.background_tasks.post_market import (  # noqa: F401
    _bg_parse_expiry_check_time, _task_expiry_check, _task_nav_compute,
    _task_monthly_statement, _bg_compute_and_send_statement, _bg_statement_audit,
    _send_one_monthly_statement, _monthly_statement_html, _html_inr, _run_close_once,
    _NAV_FORCE_GRACE, _nav_resolve_clamped_target, _run_nav_compute_once,
    _strategy_snapshot_notional_by_id, _strategy_snapshot_algo_pnl_fallback_by_id,
    _run_strategy_snapshot_once, _run_monthly_statement_once, _run_late_night_once,
    _task_post_market_cron,
)
from backend.api.background_tasks.session_cycle import (  # noqa: F401
    trigger_close_snapshot, trigger_settlement_capture, _snapshot_probe_nse_mcx,
    _snapshot_fire, _snapshot_unsub_nonmcx, _snapshot_stop_ticker, _snapshot_restart_ticker,
    _build_settlement_map, _pcf_marker_date, _pcf_mark_done, _pcf_eod_already_fired_today,
    _sg_recover_close_reset, _sg_recover_nonmcx_close, _sg_recover_nonmcx_snapshot,
    _sg_recover_mcx_close, _sg_recover_mcx_snapshot, _sg_recover_ticker_connect,
    _session_guard, _mcx_eod_close_boundary_ist, _preload_snapshot_sentinels,
    _ds_startup_snapshot, _ds_tick_prev_close_fix, _ds_tick_nonmcx_unsub,
    _ticker_window_end, _ds_tick_mcx_stop, _edb_marker_date, _edb_mark_done,
    _ds_tick_expiry_devolve_backfill, _CAL_OPEN, _CAL_CLOSED, _CAL_UNKNOWN,
    _TICKER_RECHECK_INTERVAL_S, _ticker_calendar_mark, ticker_connected_today,
    get_ticker_calendar_status, _ticker_calendar_verdict, _TICKER_CALENDAR_CLOSED_REASON,
    _ticker_calendar_decide_and_act, _ticker_calendar_refresh_idle_status,
    _ds_tick_ticker_restart, _sweep_stale_drafts, _draft_sweep_is_trading_day,
    _ds_tick_draft_sweep, _msr_marker_date, _msr_mark_done, _market_status_window_end,
    _market_status_agent_is_active, _ds_tick_market_status_report, _task_daily_snapshot,
)
from backend.api.background_tasks.data_refresh import (  # noqa: F401
    _task_instruments, _task_chain_instruments, _hr_marker_date, _hr_mark_done,
    _hr_needs_catchup, _task_holiday_refresh, _task_hedge_proxy_regression,
)
from backend.api.background_tasks.ops_tasks import (  # noqa: F401
    _task_sim_cleanup, _task_mcp_audit_cleanup, _visitor_report_send_telegram_today,
    _task_visitor_log_daily, _task_broker_issue_daily, _DEPLOY_SYNC_STATE,
    _DEPLOY_SYNC_GRACE_SECONDS, _deploy_sync_repo_root, _deploy_sync_local_branch,
    _deploy_sync_git_heads, _deploy_sync_decision, _task_deploy_sync_check,
)
from backend.api.background_tasks.order_tasks import (  # noqa: F401
    _task_open_order_watchdog, _task_order_poll, _AUTO_RELEASE_CATEGORIES,
    _AUTO_RELEASE_FAILED_ALERTED, _agent_close_auto_release_sweep_once, _STUCK_OPEN_RETRIED,
    _STUCK_OPEN_ALERTED, _stuck_open_halt_active, _stuck_open_retry_chase,
    _recover_stuck_open_agent_close_rows, _task_agent_close_auto_release,
    _recover_query_and_cancel_resting, _recover_chase_already_filled,
    _HALT_DEFERRED_LIVE_CHASE_ROWS, _recover_one_live_chase_row, recover_live_chases,
    _recover_halt_deferred_live_chases_once,
)
from backend.api.background_tasks.warm_tasks import (  # noqa: F401
    _snapshot_book_symbols, _sparkline_collect_watchlist,
    _sparkline_collect_holdings_cached, _sparkline_collect_holdings_live,
    _sparkline_collect_positions, _sparkline_collect_snapshot, _sparkline_collect_movers,
    _task_sparkline_warm, _bg_resolve_watchlist_sym, _backfill_collect_watchlist,
    _bg_append_book_symbols, _backfill_collect_holdings, _backfill_collect_positions,
    _backfill_collect_movers, _backfill_apply_cap, _backfill_run_ohlcv,
    _backfill_run_intraday, _task_warm_backfill,
)
from backend.api.background_tasks.ticker_watchdog import (  # noqa: F401
    _ticker_alert_state, _watchdog_deferred_recycle, _watchdog_check_market_open,
    _watchdog_handle_recovery, _watchdog_select_failover, _bg_build_degraded_msg,
    _watchdog_alert_degraded, _bg_watchdog_reset_alert_state,
    _bg_watchdog_failover_or_alert, _bg_watchdog_one_cycle, _watchdog_cutover_heal_loop,
    _task_ticker_watchdog,
)
from backend.api.background_tasks.retention import (  # noqa: F401
    _apply_retention, _task_purge_persistence_caches, _task_purge_audit_log,
    _task_purge_visitor_log, _task_purge_impersonation_events,
    _task_purge_admin_email_events,
)
from backend.api.background_tasks.lifecycle import (  # noqa: F401
    _task_market_lifecycle, _task_closed_hours_refresh,
)
from backend.api.background_tasks.perf_snapshot import (  # noqa: F401
    _parse_perf_snapshot_rows, _merge_runtime_into_rows, _task_perf_snapshot,
    _task_purge_perf_snapshots,
)

from backend.api.background_tasks.trade_fill_poll import start_tasks as _start_trade_fill_tasks  # noqa: E402

async def _supervised(coro_fn, *, name: str, restart_delay: int = 60) -> None:
    """Supervisor wrapper for long-running background tasks.

    Runs ``coro_fn()`` in a loop. If the coroutine raises an unhandled
    exception it is logged and the task is restarted after ``restart_delay``
    seconds, preventing silent task death. CancelledError propagates normally
    so Litestar shutdown still cancels all tasks cleanly.

    Usage::

        asyncio.create_task(_supervised(_task_foo, name="foo"))
        asyncio.create_task(_supervised(lambda: _task_bar(state), name="bar"))
    """
    while True:
        try:
            await coro_fn()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                f"[BG-CRASH] {name} crashed — restarting in {restart_delay}s"
            )
            await asyncio.sleep(restart_delay)


async def on_startup(app) -> None:
    """Start all background tasks. Called by Litestar on startup."""
    logger.info("Background: on_startup entered")
    state: dict = {}
    # Kick the batched WebSocket-event persist loop — collapses bursts of
    # agent fires into one-commit-per-second instead of one-task-per-event.
    from backend.api.routes.algo import start_persist_flush
    logger.info("Background: calling start_persist_flush")
    start_persist_flush()
    # Restore _snapshot_fired_today from DB so SessionGuard doesn't re-fire
    # EOD snapshots that already exist from a prior process run.
    try:
        await _preload_snapshot_sentinels()
    except Exception as _pre_exc:
        logger.warning("Background: sentinel preload failed (non-fatal) — %s", _pre_exc)
    logger.info("Background: running session guard (startup recovery)")
    try:
        await _session_guard()
    except Exception as _sg_exc:
        logger.warning("Background: session guard failed (non-fatal) — %s", _sg_exc)
    # Sprint 6 (D1/OD-6) — one-shot prod live-only cutover migration.
    # MUST run before a single `asyncio.create_task()` below so nothing
    # can race it into re-registering a stray non-live row this
    # migration is retiring (see `run_prod_live_only_migration()`'s own
    # docstring for why "before `app.state.bg_tasks` exists at all" is
    # the real guarantee, not merely "before `recover_from_db()`").
    # No-op on dev and on every prod boot after the first.
    try:
        from backend.api.algo.paper import run_prod_live_only_migration
        await run_prod_live_only_migration()
    except Exception as _plo_exc:
        logger.warning(
            "Background: prod live-only migration failed (non-fatal) — %s",
            _plo_exc,
        )
    logger.info("Background: start_persist_flush done, creating tasks")
    app.state.bg_tasks = [
        # One-shot task (hydrate + spawn, returns quickly) — NOT wrapped in
        # _supervised (which loops forever on any normal return; see
        # _task_market's docstring for why that would tight-loop).
        asyncio.create_task(_task_market(state), name="bg-market"),
        asyncio.create_task(_supervised(_task_news_keepwarm,                   name="bg-news-keepwarm"),   name="bg-news-keepwarm"),
        asyncio.create_task(_supervised(lambda: _task_performance(state),      name="bg-performance"),     name="bg-performance"),
        asyncio.create_task(_supervised(_task_expiry_check,                    name="bg-expiry"),          name="bg-expiry"),
        asyncio.create_task(_supervised(_task_instruments,                     name="bg-instruments"),     name="bg-instruments"),
        asyncio.create_task(_supervised(_task_chain_instruments,               name="bg-chain-instruments"), name="bg-chain-instruments"),
        asyncio.create_task(_supervised(_task_daily_snapshot,                  name="bg-daily-snapshot"),  name="bg-daily-snapshot"),
        asyncio.create_task(_supervised(_task_sim_cleanup,                     name="bg-sim-cleanup"),     name="bg-sim-cleanup"),
        asyncio.create_task(_supervised(_task_mcp_audit_cleanup,               name="bg-mcp-audit-cleanup"), name="bg-mcp-audit-cleanup"),
        asyncio.create_task(_supervised(_task_visitor_log_daily,               name="bg-visitor-log"),     name="bg-visitor-log"),
        asyncio.create_task(_supervised(lambda: _task_sparkline_warm(state),   name="bg-sparkline-warm"),  name="bg-sparkline-warm"),
        asyncio.create_task(_supervised(lambda: _task_ticker_watchdog(state),  name="bg-ticker-watchdog"), name="bg-ticker-watchdog"),
        asyncio.create_task(_supervised(_task_holiday_refresh,                 name="bg-holiday-refresh"), name="bg-holiday-refresh"),
        asyncio.create_task(_supervised(_task_hedge_proxy_regression,          name="bg-hedge-proxy-regression"), name="bg-hedge-proxy-regression"),
        # `_task_trail_stop`/`_task_oco_pair_watcher` removed (Bracket/Template-GTT
        # removal, T3.2, 2026-11; see the sub-sprint report for the live-GTT
        # deploy-coupling note). Per-fill `trade_fills` poll (prod-only, see
        # background_tasks/trade_fill_poll.py) registers here via spawn_retained.
        *_start_trade_fill_tasks(_supervised),
        asyncio.create_task(_supervised(_task_open_order_watchdog,              name="bg-open-order-watchdog"), name="bg-open-order-watchdog"),
        # "Order poll" (2026-10-23) — periodic, chase-independent
        # broker-truth sweep covering every live OPEN/CANCEL_FAILED
        # order, not just chase-driven ones. See
        # backend/api/algo/order_poll.py's module docstring.
        asyncio.create_task(_supervised(_task_order_poll,                      name="bg-order-poll"),      name="bg-order-poll"),
        # Sprint 3 (auto-close-short-option plan) — generic AGENT_CLOSE
        # hold auto-release scan. See _task_agent_close_auto_release's
        # own docstring for the kill-switch semantics.
        asyncio.create_task(_supervised(_task_agent_close_auto_release,       name="bg-agent-close-auto-release"), name="bg-agent-close-auto-release"),
        # _task_post_market_cron consolidates: close summary, NAV snapshot,
        # strategy snapshot, monthly statement, and late-night app_messages
        # cleanup — all in one poll-and-debounce loop (30 s cadence).
        asyncio.create_task(_supervised(lambda: _task_post_market_cron(state), name="bg-post-market-cron"), name="bg-post-market-cron"),
        asyncio.create_task(_supervised(_task_purge_persistence_caches,        name="bg-purge-persistence"), name="bg-purge-persistence"),
        asyncio.create_task(_supervised(_task_purge_audit_log,                 name="bg-purge-audit-log"), name="bg-purge-audit-log"),
        asyncio.create_task(_supervised(_task_purge_visitor_log,               name="bg-purge-visitor-log"), name="bg-purge-visitor-log"),
        asyncio.create_task(_supervised(_task_purge_impersonation_events,      name="bg-purge-impersonation-events"), name="bg-purge-impersonation-events"),
        asyncio.create_task(_supervised(_task_purge_admin_email_events,        name="bg-purge-admin-email-events"), name="bg-purge-admin-email-events"),
        asyncio.create_task(_supervised(_task_market_lifecycle,                name="bg-market-lifecycle"), name="bg-market-lifecycle"),
        asyncio.create_task(_supervised(_task_closed_hours_refresh,            name="bg-closed-hours-refresh"), name="bg-closed-hours-refresh"),
        asyncio.create_task(_supervised(_task_warm_backfill,                   name="bg-warm-backfill"),   name="bg-warm-backfill"),
        asyncio.create_task(_supervised(_task_perf_snapshot,                   name="bg-perf-snapshot"),   name="bg-perf-snapshot"),
        asyncio.create_task(_supervised(_task_purge_perf_snapshots,            name="bg-purge-perf-snapshots"), name="bg-purge-perf-snapshots"),
        asyncio.create_task(_supervised(_task_broker_issue_daily,               name="bg-broker-daily"),         name="bg-broker-daily"),
        asyncio.create_task(_supervised(_task_deploy_sync_check,                name="bg-deploy-sync-check"), name="bg-deploy-sync-check"),
    ]
    # Mode 2 (real-data paper) runs on BOTH main and dev branches.
    # The PaperTradeEngine singleton processes its open-order book against
    # real Kite quotes every 5 s so paper orders follow a realistic chase
    # lifecycle (fill / modify / unfilled) without ever hitting Kite's
    # order endpoint.  The live agent engine is a separate concern gated
    # inside _task_performance by its own is_prod_branch check; paper mode
    # is independent of that gate and must be active wherever operators
    # can select PAPER (including dev.ramboq.com).
    from backend.api.algo.paper import get_prod_paper_engine
    paper_engine = get_prod_paper_engine()
    # Re-register OPEN paper orders from the DB so a service restart
    # doesn't leave in-flight chases stranded (their AlgoOrder rows
    # would stay OPEN forever otherwise).
    try:
        recovered = await paper_engine.recover_from_db()
        if recovered:
            logger.info(f"Background: paper engine recovered {recovered} "
                        "OPEN order(s) from previous run")
    except Exception as e:
        logger.warning(f"Background: paper engine recovery failed: {e}")
    # Restart any live chase_order tasks that were interrupted by a
    # service restart (OPEN + engine=live + next_attempt_at IS NOT NULL
    # + updated_at > 120 s ago).
    try:
        await asyncio.sleep(3)  # allow SQLAlchemy pool to bind before first DB query
        await recover_live_chases()
    except Exception as e:
        logger.warning(f"Background: live chase recovery failed: {e}")
    app.state.bg_tasks.append(
        asyncio.create_task(paper_engine.tick_loop(interval_seconds=5),
                            name="bg-paper-chase")
    )
    logger.info("Background: all tasks started (market, performance, post-market-cron, "
                "expiry, instruments, daily-snapshot, visitor-log, sparkline-warm, "
                "ticker-watchdog, paper-chase)")


# Upper bound on how long shutdown waits for background tasks to honour
# cancellation. Kept well under the unit's TimeoutStopSec so a task that
# swallows CancelledError (or sits in a blocking call) cannot push the
# process into a SIGKILL.
_SHUTDOWN_CANCEL_TIMEOUT_S = 10.0


async def _cancel_and_wait(tasks: "list[asyncio.Task]", timeout: float) -> "list[asyncio.Task]":
    """Cancel every unfinished task at once and wait up to ``timeout``
    seconds in total (not per task). Returns the tasks that were still
    running afterwards; never raises."""
    pending = [t for t in tasks if t is not None and not t.done()]
    for t in pending:
        t.cancel()
    if not pending:
        return []
    _done, still = await asyncio.wait(pending, timeout=timeout)
    return list(still)


async def on_shutdown(app) -> None:
    """Cancel all background tasks. Called by Litestar on shutdown.

    Tasks are cancelled together and awaited under one shared deadline:
    the previous sequential ``await task`` could block forever on one
    task that ignores cancellation, which ran the restart into the stop
    timeout and a SIGKILL (prod, 2026-12-23 23:35 IST).
    """
    tasks: list[asyncio.Task] = list(getattr(app.state, 'bg_tasks', []))
    # _DAILY_CONTENT_TASK is spawned dynamically (from _task_market's
    # startup call or _task_holiday_refresh's 05:30 wake-up), not part of
    # app.state.bg_tasks — cancel it explicitly so shutdown doesn't leave
    # a dangling market/news refresh mid-flight.
    # The handle is rebound by the spawner, so read it off its owning module.
    tasks.append(_bt_market_content._DAILY_CONTENT_TASK)
    stragglers = await _cancel_and_wait(tasks, _SHUTDOWN_CANCEL_TIMEOUT_S)
    if stragglers:
        logger.warning(
            "Background: %d task(s) ignored cancellation for %.0fs, abandoning: %s",
            len(stragglers), _SHUTDOWN_CANCEL_TIMEOUT_S,
            ", ".join(t.get_name() for t in stragglers[:10]),
        )
    _executor.shutdown(wait=False)
    logger.info("Background: all tasks stopped")


# ---------------------------------------------------------------------------
# Patch / state routing
# ---------------------------------------------------------------------------
# Function bodies now live in ``backend.api.background_tasks.*`` and resolve
# their globals there, so a plain re-export would make ``mock.patch(
# "backend.api.background.X")`` silently stop affecting them. This module class
# routes every attribute write to the facade AND to each module that holds the
# same name, and routes the rebindable-state names to their single owner.

_SUBMODULES = (
    _bt_common,
    _bt_perf_refresh,
    _bt_post_market,
    _bt_session_cycle,
    _bt_market_status,
    _bt_broker_fetch,
    _bt_market_content,
    _bt_pnl_sync,
    _bt_data_refresh,
    _bt_ops_tasks,
    _bt_order_tasks,
    _bt_warm_tasks,
    _bt_ticker_watchdog,
    _bt_retention,
    _bt_lifecycle,
    _bt_perf_snapshot,
)

# Names rebound with ``global`` somewhere: they are NOT copied into this module's
# namespace (a copy would go stale on rebind); reads/writes/deletes go to the owner.
_STATE_OWNER = {
    '_DAILY_CONTENT_TASK': _bt_market_content,
    '_MARKET_STATUS_CACHE': _bt_market_status,
    '_MARKET_STATUS_CACHE_DATE': _bt_market_status,
    '_PERF_KICK_EVENT': _bt_perf_refresh,
    '_PNL_SYNC_TASK': _bt_pnl_sync,
    '_TICKER_CALENDAR_STATE': _bt_session_cycle,
    '_expiry_last_run_date': _bt_post_market,
    '_intraday_equity': _bt_perf_refresh,
    '_intraday_equity_date': _bt_perf_refresh,
    '_snapshot_fired_today': _bt_session_cycle,
    '_ticker_restart_done_global': _bt_session_cycle,
    '_ticker_stop_done_global': _bt_session_cycle,
    '_unsub_nonmcx_done_global': _bt_session_cycle,
}


class _FacadeModule(types.ModuleType):
    def __dir__(self):
        return sorted(set(super().__dir__()) | set(_STATE_OWNER))

    def __getattr__(self, name):
        owner = _STATE_OWNER.get(name)
        if owner is not None:
            return getattr(owner, name)
        raise AttributeError(f"module {self.__name__!r} has no attribute {name!r}")

    def __setattr__(self, name, value):
        owner = _STATE_OWNER.get(name)
        if owner is not None:
            setattr(owner, name, value)
            return
        super().__setattr__(name, value)
        for _m in _SUBMODULES:
            if name in _m.__dict__:
                setattr(_m, name, value)

    def __delattr__(self, name):
        owner = _STATE_OWNER.get(name)
        if owner is not None:
            delattr(owner, name)
            return
        super().__delattr__(name)
        for _m in _SUBMODULES:
            if name in _m.__dict__:
                delattr(_m, name)


sys.modules[__name__].__class__ = _FacadeModule
