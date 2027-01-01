"""Every process that uses a setting, and what a change asks of it (#147). Data only;
`settings_live` acts on it, `test_settings_registry.py` enforces it:

- every long-running task is listed, under its task name;
- every seeded setting key has at least one entry.

RESTART  values bound at start: the task runs again, alone, from its idle point.
RETIME   keeps its in-memory state, recomputes its current wait.
REBUILD  derived state (handler levels, caches) is rebuilt by a subscriber.
READ     the new value is enough: read at each use.
UNUSED   seeded, no reader.
"""
from __future__ import annotations

RESTART, RETIME, REBUILD, READ, UNUSED = "restart", "retime", "rebuild", "read", "unused"


def _k(prefix: str, names: str) -> "tuple[str, ...]":
    return tuple(f"{prefix}.{n}" for n in names.split())


_EXPIRY = _k("expiry", (
    "close_marketable_attempts close_max_through_pct close_intrinsic_slack_pct "
    "close_intrinsic_min_slack_pct close_one_sided_max_pct close_hold_minutes itm_buffer_pct "
    "itm_buffer_pct_overrides preclose_alert_before_close_min auto_close_before_close_min "
    "netting_break_margin_pct "
    "cycle2_place_before_close_min cycle2_hold_minutes latest_release_before_close_min "
    "freeze_qty_by_underlying cycle1_chase_tier cycle2_chase_tier devolve_backfill_after_close_min "
    "urgent_alert_before_close_min post_close_report_after_min post_close_report_window_min "
    "release_halt_check_before_close_min deadman_after_cycle_start_min "
    "readiness_check_after_open_min readiness_check_window_min")) + (
    "algo.expiry_ntm_buffer_pct", "hold.expiry_close_released")
_CHASE = _k("algo", "chase_interval_seconds aggression_step max_attempts chase_rejection_backoff_seconds")
_GENAI = _k("genai", ("thinking_budget fallback_model backup_provider_enabled backup_base_url "
                      "backup_model backup_timeout_s")) + ("notifications.genai_enabled",)
_CLAUDE_GATE = _k("market", "claude_primary_enabled claude_wait_until_ist")
_FEED = ("notifications.market_feed_enabled",)
_CONTENT = _GENAI + _CLAUDE_GATE + _FEED

# What each market cycle task reads (its `uses=`): a saved change of one of these gives
# that task, and no other, the treatment of a server restart.
USES_CALENDAR_REFRESH = ("market.extra_trading_days", "connections.retry_count")
USES_CONTENT_MARKET = _GENAI + _CLAUDE_GATE
USES_CONTENT_NEWS = _FEED
USES_CONTENT_OUTLOOK = _GENAI
USES_CONTENT_DIGEST: "tuple[str, ...]" = ()         # publishes the non-AI digest and alerts
USES_MARKET_STATUS = ("market.extra_trading_days", "execution.dev_active")
USES_TICKER_CONNECT = ("market.extra_trading_days", "execution.dev_active")
USES_SPARKLINE_WARM = ("execution.dev_active",)
USES_PRICE_SNAPSHOT = ("market.extra_trading_days", "market_lifecycle.settled_offset_min")
USES_MONTHLY_STATEMENT = ("notifications.monthly_statement_email", "execution.dev_active")
USES_APP_MESSAGES_PRUNE = ("execution.dev_active",)
USES_HEDGE_REGRESSION = _k(
    "hedge_proxies", "regression_enabled regression_window_days regression_max_age_days")
USES_SIM_CLEANUP = ("simulator.iteration_retention_days",)
USES_PURGE_PERSISTENCE = _k(
    "retention", "algo_events_days algo_order_events_days auth_tokens_days")
USES_MCP_AUDIT_CLEANUP = ("mcp.audit_retention_days",)
USES_PURGE_AUDIT_LOG = ("retention.audit_log_days",)
USES_PURGE_VISITOR_LOG = ("retention.visitor_log_days",)
USES_PURGE_IMPERSONATION = ("retention.impersonation_events_days",)
USES_PURGE_ADMIN_EMAIL = ("retention.admin_email_events_days",)
USES_PERF_SNAPSHOT = ("perf_snapshot.runtime_enabled", "perf_snapshot.runtime_timeout_s")
USES_PURGE_PERF = ("retention.perf_snapshots_days",)
USES_VISITOR_LOG = ("visitors.report_time_ist",)
USES_CLOSE_SUMMARY = ("performance.close_summary_offset_min",
                      "notifications.market_summary_enabled")
USES_SETTLED_OFFSET = ("market_lifecycle.settled_offset_min",)
USES_DEVOLVE_BACKFILL = ("expiry.devolve_backfill_after_close_min",)
_MAINT = (USES_MONTHLY_STATEMENT + USES_APP_MESSAGES_PRUNE + USES_HEDGE_REGRESSION
          + USES_SIM_CLEANUP + USES_PURGE_PERSISTENCE + USES_MCP_AUDIT_CLEANUP
          + USES_PURGE_AUDIT_LOG + USES_PURGE_VISITOR_LOG + USES_PURGE_IMPERSONATION
          + USES_PURGE_ADMIN_EMAIL + USES_PERF_SNAPSHOT + USES_PURGE_PERF)
_CYCLE = tuple(dict.fromkeys(USES_CALENDAR_REFRESH + USES_CONTENT_MARKET + USES_CONTENT_NEWS
                             + USES_CONTENT_OUTLOOK + USES_CONTENT_DIGEST + USES_MARKET_STATUS
                             + USES_PRICE_SNAPSHOT + USES_TICKER_CONNECT + USES_SPARKLINE_WARM
                             + USES_VISITOR_LOG + USES_CLOSE_SUMMARY + USES_SETTLED_OFFSET
                             + USES_DEVOLVE_BACKFILL + _MAINT))

# name -> (classification, keys)
PROCESSES: "dict[str, tuple[str, tuple[str, ...]]]" = {
    # -- API background tasks (task names of background.on_startup) -----------
    "bg-open-order-watchdog": (RESTART, ("orders.open_order_watchdog_seconds", "polling.slow_ms")),
    "bg-order-poll": (RESTART, ("orders.order_poll_seconds", "performance.refresh_interval")),
    "bg-trade-fill-poll": (RESTART, ("polling.trade_fill_poll_seconds",)),
    "bg-agent-close-auto-release": (RESTART, ("hold.agent_close_auto_release_poll_seconds",)),
    "bg-performance": (RETIME, ("performance.refresh_interval",)),
    # the engine never restarts (that would cancel running tasks and sends); it wakes and
    # restarts only the tasks whose `uses` holds a changed key
    "bg-market-cycle": (RETIME, _CYCLE),
    "bg-market": (READ, ("market.extra_trading_days",)),
    "bg-news-keepwarm": (READ, ("notifications.market_feed_enabled",)),
    "bg-instruments": (READ, ()),
    "bg-chain-instruments": (READ, ()),
    "bg-ticker-watchdog": (READ, ("execution.dev_active",)),
    "bg-settings-reload": (READ, ()),          # the watcher itself
    "bg-trade-fill-reconcile": (READ, ()),
    "bg-expiry-watch": (READ, _EXPIRY),
    "bg-market-lifecycle": (READ, ("market_lifecycle.settled_offset_min",)),
    "bg-closed-hours-refresh": (READ, ()),
    "bg-warm-backfill": (READ, ()),
    "bg-broker-daily": (READ, ()),
    "bg-deploy-sync-check": (READ, ()),
    "bg-paper-chase": (READ, ("simulator.chase_max_attempts",)),
    # -- broker connection service tasks (function names) ---------------------
    "_ticker_watchdog": (READ, _k(
        "kite_ticker", "unhealthy_threshold swap_cooldown_seconds all_down_watchdog_seconds")),
    "_health_heartbeat": (READ, ()),
    "_task_prewarm_tokens": (READ, ("connections.retry_count",)),
    "_task_daily_ticker_cycle": (READ, ("market.extra_trading_days",)),
    "conn-settings-reload": (READ, ()),
    "reload_forever": (READ, ()),                         # the watcher
    # -- other long-running loops ---------------------------------------------
    "run_forever": (READ, ("log.retention_days",)),       # log store writer
    "_flush_loop": (READ, ()),                            # event queues
    "periodic_flush_loop": (READ, ()),                    # perf stats
    "_run_loop": (READ, ()),                              # a sim or replay run
    "_send_loop": (READ, ()),                             # one websocket
    "_recv_loop": (READ, ()),
    "tick_loop": (READ, ()),                              # paper chase (bg-paper-chase)
    # -- work inside a request or an agent cycle ------------------------------
    "alerts-and-agents": (READ, _k("alerts", (
        "cooldown_minutes rate_window_min baseline_offset_min suppress_delta_abs "
        "suppress_delta_pct show_underlying_breakdown max_underlyings_per_alert "
        "show_rate_in_static_alerts summary_show_underlying_breakdown fire_at_window_sec "
        "urgent_repeat_count")) + ("performance.open_summary_offset_min",
                                   "notifications.telegram_enabled", "notifications.email_enabled",
                                   "notifications.agent_alerts_enabled",
                                   "notifications.visitor_report_enabled")),
    "expiry-engine": (READ, _EXPIRY),
    "chase": (READ, _CHASE),                    # a running chase keeps its parameters
    "orders-and-preflight": (READ, (
        "orders.default_account", "orders.postback_require_token",
        "preflight.enforce_margin_dhan", "preflight.enforce_margin_groww",
        "preflight.margin_blocks_placement", "execution.default_agent_trade_mode",
        "execution.dev_active", "templates.wing_max_spread_pct")),
    "simulator-and-replay": (READ, _k("simulator", (
        "positions_every_n_ticks auto_stop_minutes default_rate_ms default_spread_pct "
        "chase_max_attempts default_iterations default_max_minutes default_regimes "
        "default_seed_mode default_force_close_on_timeout notify_during_run "
        "block_during_market_hours")) + ("replay.max_days", "replay.auto_stop_minutes")),
    "api-requests": (READ, (
        "auth.enforce_password_standard", "audit.log_failed_mutations", "debug.ohlcv_trace",
        "retention.list_funds_hard_cap", "visitors.ignore_ips", "visitors.ignore_companies",
        "visitors.retention_days", "connections.price_account", "quote.cached_first_s",
        "quote.stale_max_s") + _k("perf", "slow_call_ms slow_route_ms executor_queue_depth window_minutes")),
    "broker-calls": (READ, ("connections.retry_count", "connections.price_account",
                            "connections.sparkline_account")),
    "open-pages": (READ, _k("polling", "idle_timeout_min book_live_ms book_closed_ms")
                   + ("pulse.tick_interval_ms",)),
    # -- derived state (subscribers) ------------------------------------------
    "log-handlers": (REBUILD, _k("logging", "file_log_level console_log_level error_log_level")),
    "log-store": (REBUILD, ("log.db_min_level",)),
    "market-probe": (REBUILD, ("market.bellwether_symbols",)),
    "api-caches": (REBUILD, _EXPIRY + _CHASE + _CONTENT + ("market.extra_trading_days",)),
    "no-reader": (UNUSED, ("algo.default_target_pct", "ui.ltp_flash_pct", "compliance.algo_id")),
}
