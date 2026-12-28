# Live settings (#147)

A saved setting takes effect in the running system. No restart of the server.

## How a save flows

1. The route (or `upsert_setting` / global switches / mode switch) commits the row.
2. The value goes into the process cache before the request returns.
3. `settings_live` acts on the changed key: rebuilds derived state, restarts or re-times the
   service that depends on it, drops API caches built from the old value, and tells open pages
   (`{"event": "settings_changed", "keys": [...]}` on `/ws/performance`; names, never values).
4. The watcher (`reload_forever`) re-reads the table every 30 s in the API and in the broker
   connection service, so a change made by another process, a script or SQL is picked up.

A change never runs a job by itself. Done markers, attempt limits and "once per day" rules
still decide what may run.

The connection service is shared by prod and dev and reads the **prod** database: a value
saved on dev never reaches it.

## Classification table

`backend/shared/helpers/settings_registry.py` is the one table (`settings_live` acts on it).
`test_settings_registry.py` fails when a background task is started without an entry, or a
seeded key has none.

- restart required: the value is bound at start; that task alone runs again.
- re-times in place: the loop keeps its memory and recomputes its wait. A restart would
  repeat alerts and summaries (performance), or cancel running tasks and sends (market cycle).
- rebuilt in place: derived state is rebuilt by a subscriber.
- new value is enough: read at each use.

A restart happens only at the loop's idle point, never during a pass, so an order, chase or
send is not cut. Saves made during a pass are remembered; several saves give one restart. A
task that fails after a restart is logged (`[BG-CRASH]`) and retried after 60 s by the same
supervisor as at boot; the others are not affected. The connection service has no restart
entries and broker sessions are never restarted.

| Process | Classification | Keys |
|---|---|---|
| bg-open-order-watchdog | restart required | `orders.open_order_watchdog_seconds`; `polling.slow_ms` |
| bg-order-poll | restart required | `orders.order_poll_seconds`; `performance.refresh_interval` |
| bg-trade-fill-poll | restart required | `polling.trade_fill_poll_seconds` |
| bg-agent-close-auto-release | restart required | `hold.agent_close_auto_release_poll_seconds` |
| bg-performance | re-times in place | `performance.refresh_interval` |
| bg-expiry | re-times in place | `algo.expiry_check_time` |
| bg-visitor-log | re-times in place | `visitors.report_time_ist` |
| bg-market-cycle | re-times in place | `genai.{thinking_budget, fallback_model, backup_provider_enabled, backup_base_url, backup_model, backup_timeout_s}`; `market.{claude_primary_enabled, claude_wait_until_ist, extra_trading_days}`; `notifications.{genai_enabled, market_feed_enabled}`; `execution.dev_active` |
| log-handlers | rebuilt in place | `logging.{file_log_level, console_log_level, error_log_level}` |
| log-store | rebuilt in place | `log.{db_min_level, retention_days}` |
| market-probe | rebuilt in place | `market.bellwether_symbols` |
| api-caches | rebuilt in place | `expiry.{close_marketable_attempts, close_max_through_pct, close_intrinsic_slack_pct, close_intrinsic_min_slack_pct, close_one_sided_max_pct, close_hold_minutes, itm_buffer_pct, itm_buffer_pct_overrides, preclose_alert_before_close_min, auto_close_before_close_min, cycle2_place_before_close_min, cycle2_hold_minutes, latest_release_before_close_min, freeze_qty_by_underlying, cycle1_chase_tier, cycle2_chase_tier, devolve_backfill_after_close_min, urgent_alert_before_close_min, post_close_report_after_min, post_close_report_window_min, release_halt_check_before_close_min, deadman_after_cycle_start_min, readiness_check_after_open_min, readiness_check_window_min}`; `algo.{expiry_ntm_buffer_pct, chase_interval_seconds, aggression_step, max_attempts, chase_rejection_backoff_seconds}`; `hold.expiry_close_released`; `genai.{thinking_budget, fallback_model, backup_provider_enabled, backup_base_url, backup_model, backup_timeout_s}`; `market.{claude_primary_enabled, claude_wait_until_ist, extra_trading_days}`; `notifications.{genai_enabled, market_feed_enabled}` |
| bg-market | new value is enough | `market.extra_trading_days` |
| bg-news-keepwarm | new value is enough | `notifications.market_feed_enabled` |
| bg-instruments | new value is enough | (no settings) |
| bg-chain-instruments | new value is enough | (no settings) |
| bg-daily-snapshot | new value is enough | (no settings) |
| bg-sim-cleanup | new value is enough | `simulator.iteration_retention_days` |
| bg-mcp-audit-cleanup | new value is enough | `mcp.audit_retention_days` |
| bg-sparkline-warm | new value is enough | `execution.dev_active` |
| bg-ticker-watchdog | new value is enough | `execution.dev_active` |
| bg-holiday-refresh | new value is enough | (no settings) |
| bg-settings-reload | new value is enough | (no settings) |
| bg-hedge-proxy-regression | new value is enough | `hedge_proxies.{regression_enabled, regression_window_days, regression_max_age_days}` |
| bg-trade-fill-reconcile | new value is enough | (no settings) |
| bg-expiry-watch | new value is enough | `expiry.{close_marketable_attempts, close_max_through_pct, close_intrinsic_slack_pct, close_intrinsic_min_slack_pct, close_one_sided_max_pct, close_hold_minutes, itm_buffer_pct, itm_buffer_pct_overrides, preclose_alert_before_close_min, auto_close_before_close_min, cycle2_place_before_close_min, cycle2_hold_minutes, latest_release_before_close_min, freeze_qty_by_underlying, cycle1_chase_tier, cycle2_chase_tier, devolve_backfill_after_close_min, urgent_alert_before_close_min, post_close_report_after_min, post_close_report_window_min, release_halt_check_before_close_min, deadman_after_cycle_start_min, readiness_check_after_open_min, readiness_check_window_min}`; `algo.expiry_ntm_buffer_pct`; `hold.expiry_close_released` |
| bg-post-market-cron | new value is enough | `performance.close_summary_offset_min`; `notifications.{market_summary_enabled, monthly_statement_email}` |
| bg-purge-persistence | new value is enough | `retention.{algo_events_days, algo_order_events_days, auth_tokens_days}` |
| bg-purge-audit-log | new value is enough | `retention.audit_log_days` |
| bg-purge-visitor-log | new value is enough | `retention.visitor_log_days` |
| bg-purge-impersonation-events | new value is enough | `retention.impersonation_events_days` |
| bg-purge-admin-email-events | new value is enough | `retention.admin_email_events_days` |
| bg-market-lifecycle | new value is enough | `market_lifecycle.settled_offset_min` |
| bg-closed-hours-refresh | new value is enough | (no settings) |
| bg-warm-backfill | new value is enough | (no settings) |
| bg-perf-snapshot | new value is enough | `perf_snapshot.{runtime_enabled, runtime_timeout_s}` |
| bg-purge-perf-snapshots | new value is enough | `retention.perf_snapshots_days` |
| bg-broker-daily | new value is enough | (no settings) |
| bg-deploy-sync-check | new value is enough | (no settings) |
| bg-paper-chase | new value is enough | `simulator.chase_max_attempts` |
| _ticker_watchdog | new value is enough | `kite_ticker.{unhealthy_threshold, swap_cooldown_seconds, all_down_watchdog_seconds}` |
| _health_heartbeat | new value is enough | (no settings) |
| _task_prewarm_tokens | new value is enough | `connections.retry_count` |
| _task_daily_ticker_cycle | new value is enough | `market.extra_trading_days` |
| conn-settings-reload | new value is enough | (no settings) |
| alerts-and-agents | new value is enough | `alerts.{cooldown_minutes, rate_window_min, baseline_offset_min, suppress_delta_abs, suppress_delta_pct, show_underlying_breakdown, max_underlyings_per_alert, show_rate_in_static_alerts, summary_show_underlying_breakdown, fire_at_window_sec, urgent_repeat_count}`; `performance.open_summary_offset_min`; `notifications.{telegram_enabled, email_enabled, agent_alerts_enabled, visitor_report_enabled}` |
| expiry-engine | new value is enough | `expiry.{close_marketable_attempts, close_max_through_pct, close_intrinsic_slack_pct, close_intrinsic_min_slack_pct, close_one_sided_max_pct, close_hold_minutes, itm_buffer_pct, itm_buffer_pct_overrides, preclose_alert_before_close_min, auto_close_before_close_min, cycle2_place_before_close_min, cycle2_hold_minutes, latest_release_before_close_min, freeze_qty_by_underlying, cycle1_chase_tier, cycle2_chase_tier, devolve_backfill_after_close_min, urgent_alert_before_close_min, post_close_report_after_min, post_close_report_window_min, release_halt_check_before_close_min, deadman_after_cycle_start_min, readiness_check_after_open_min, readiness_check_window_min}`; `algo.expiry_ntm_buffer_pct`; `hold.expiry_close_released` |
| chase | new value is enough | `algo.{chase_interval_seconds, aggression_step, max_attempts, chase_rejection_backoff_seconds}` |
| orders-and-preflight | new value is enough | `orders.{default_account, postback_require_token}`; `preflight.{enforce_margin_dhan, enforce_margin_groww, margin_blocks_placement}`; `execution.{default_agent_trade_mode, dev_active}`; `templates.wing_max_spread_pct` |
| simulator-and-replay | new value is enough | `simulator.{positions_every_n_ticks, auto_stop_minutes, default_rate_ms, default_spread_pct, chase_max_attempts, default_iterations, default_max_minutes, default_regimes, default_seed_mode, default_force_close_on_timeout, notify_during_run, block_during_market_hours}`; `replay.{max_days, auto_stop_minutes}` |
| api-requests | new value is enough | `auth.enforce_password_standard`; `audit.log_failed_mutations`; `debug.ohlcv_trace`; `retention.list_funds_hard_cap`; `visitors.{ignore_ips, ignore_companies, retention_days}`; `connections.price_account`; `quote.{cached_first_s, stale_max_s}`; `perf.{slow_call_ms, slow_route_ms, executor_queue_depth, window_minutes}` |
| broker-calls | new value is enough | `connections.{retry_count, price_account, sparkline_account}` |
| open-pages | new value is enough | `polling.{idle_timeout_min, book_live_ms, book_closed_ms}`; `pulse.tick_interval_ms` |
| no-reader | no reader | `algo.default_target_pct`; `ui.ltp_flash_pct`; `compliance.algo_id` |

## Derived state

| Keys | What is rebuilt |
|---|---|
| `logging.*_log_level` | log handler levels, on any change including first load (was lost on restart) |
| `log.db_min_level` | DB log handler level |
| `market.bellwether_symbols` | market probe caches |
| `expiry.*`, `algo.*`, `hold.*` | cached expiry close plans |
| `market.*` | cached market status and market content responses |
| `genai.*`, `notifications.*` | cached market content and news responses |

## Other fixes

- The connection service never loaded the settings table, so `kite_ticker.*`,
  `connections.retry_count` and `log.*` had no effect there. It now loads at boot and reloads.
- Simulator `set_setting` moves now sit in a separate override layer, so a reload cannot wipe
  them and stopping a simulation cannot put back an older value.

Market cycle: stage times (`at` / `until`) and retry limits are not settings (they come from
`backend_config.yaml`, `market_times` and the exchange schedule). The settings the cycle reads
are gates and bodies. A task already `done` is not run again.

Everything else is read on each use (alert and loss thresholds, chase tiers for new chases,
`expiry.*` timing, preflight gates, retention days, perf, quote, simulator defaults, genai
parameters, order and auth switches).

## Deliberate limits

- A chase, simulator run or replay already in progress keeps the parameters it started with.
- The connection service picks the ticker account by account priority, so
  `connections.sparkline_account` does not move the ticker. It and `connections.price_account`
  apply to the next broker lookup.
- `algo.default_target_pct`, `ui.ltp_flash_pct` and `compliance.algo_id` have no live reader;
  saving them changes nothing (wiring the first would change trading behaviour).
- The old expiry cycle-timing keys are ignored for an exchange whose timing comes from the
  close agent's own parameters.
- Values in `backend_config.yaml` / `secrets.yaml` are not settings and still need a restart.
- Open browser pages receive `settings_changed` but do not refetch yet (frontend work pending).

## Tests

`backend/tests/test_settings_live.py`, `backend/tests/broker/test_conn_settings_sync.py`.
