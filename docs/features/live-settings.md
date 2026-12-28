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

A change never re-runs finished work. Done markers, attempt limits, windows and "once per
day" rules still decide what may run; a market cycle task that uses the changed key is treated
as after a server restart (below).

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
task that fails after a restart is logged (`[BG-CRASH]`), alerted
(`settings_restart_failed`, via the unrouted-alert catch-all) and retried after 60 s by the same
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
| bg-market-cycle | re-times in place; restarts single tasks | `market.{extra_trading_days, claude_primary_enabled, claude_wait_until_ist}`; `connections.retry_count`; `genai.{thinking_budget, fallback_model, backup_provider_enabled, backup_base_url, backup_model, backup_timeout_s}`; `notifications.{genai_enabled, market_feed_enabled}`; `execution.dev_active` |
| log-handlers | rebuilt in place | `logging.{file_log_level, console_log_level, error_log_level}` |
| log-store | rebuilt in place | `log.db_min_level` |
| market-probe | rebuilt in place | `market.bellwether_symbols` |
| api-caches | rebuilt in place | `expiry.*`, `algo.*` chase and buffer keys, `hold.expiry_close_released`, `market.extra_trading_days` |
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
| run_forever (log store writer) | new value is enough | `log.retention_days` |
| reload_forever, _flush_loop, periodic_flush_loop, _run_loop, _send_loop, _recv_loop, tick_loop | new value is enough | (no settings) |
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
| `market.extra_trading_days` | cached market status response and the day's segment open/closed answer |

Cached market content and news are left alone: rebuilding them can call the AI provider.

## Other fixes

- The connection service never loaded the settings table, so `kite_ticker.*`,
  `connections.retry_count` and `log.*` had no effect there. It now loads at boot and reloads.
- Simulator `set_setting` moves now sit in a separate override layer, so a reload cannot wipe
  them and stopping a simulation cannot put back an older value.

## Market cycle tasks

The engine is never restarted. Each task declares `uses=`, the setting keys its gate and body
read (constants `USES_*` in `settings_registry.py`; `()` is written out). Saving one of them,
or the periodic reload finding it changed, gives that task and no other what a server restart
would give it, decided by its `catchup`:

| catchup | After a change of a used key |
|---|---|
| `ALWAYS` | one new attempt if unfinished, `failed` included |
| `LATE_ONCE`, `IN_WINDOW` | no extra attempt; a `not_applicable` row is tried again (`IN_WINDOW` only inside its window) |
| `NEVER_REPEAT` | never sent again; no extra attempt |

A `done` or `missed` row never changes. A running task is not cut: the change applies after it
ends. Saves before the next pass count once; each later save counts again. The attempt carries
`ctx.boot`, so outside 05:30-08:00 IST `content_market` and `content_outlook` ignore the day's
quota block, as after a restart. The key is matched under the cycle's country
(`storage_key`), so another country's value does not touch IN.

| Task | catchup | `uses` |
|---|---|---|
| `calendar_refresh` | ALWAYS | `market.extra_trading_days`, `connections.retry_count` |
| `content_market` | ALWAYS | `genai.{thinking_budget, fallback_model, backup_provider_enabled, backup_base_url, backup_model, backup_timeout_s}`, `notifications.genai_enabled`, `market.{claude_primary_enabled, claude_wait_until_ist}` |
| `content_news` | ALWAYS | `notifications.market_feed_enabled` |
| `content_outlook` | ALWAYS | the `genai.*` keys above, `notifications.genai_enabled` |
| `content_digest` | ALWAYS | `()` (publishes the non-AI digest and alerts) |
| `market_status_report` | NEVER_REPEAT | `market.extra_trading_days`, `execution.dev_active` |

Delivery switches (`notifications.{telegram,email,agent_alerts}_enabled`) are read when an
alert or report is delivered and are not in `uses`. Stage times and retry limits are not
settings (`backend_config.yaml`, `market_times`, the exchange schedule).
`content_news` finishes `done` when the feed is off, so switching it on does not re-run it
that day.

## Everything else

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
- Open pages: polling cadences and the default account are re-applied on `settings_changed`,
  the settings page refreshes its rows (unsaved edits stay), and Market Pulse re-reads its
  tick on its own timer. Other page settings apply on the next page load.

## Tests

`backend/tests/test_settings_live.py`, `backend/tests/test_settings_country.py`,
`backend/tests/test_market_cycle_settings_uses_2026_12_28.py`,
`backend/tests/broker/test_conn_settings_sync.py`; frontend `settingsCountry.test.js`,
`e2e/settings_country.spec.js`, `e2e/settings_live_refresh.spec.js`.

## Country-scoped settings

Every seeded key is marked global or country-scoped in
`backend/shared/helpers/settings_country.py` (a test fails on an unmarked key). The countries
are those with a market cycle (only IN). IN keeps the plain keys; another country's value is
stored as `<category>.<cc>.<name>`, has no default, and `country_value` raises rather than
read IN's. A save of a country row goes through the same path and reaches the same services
and subscribers as its key. The settings and exchange-schedule APIs take `?country=`
(default IN, unknown rejected); global keys ignore it. `exchange_schedule` has no country
column: all its gates are Indian, so another country has no rows until gates are mapped.

Before a second country is added: today's readers of scoped keys live in IN's modules and
read the plain key, and none has a cycle in hand. They must call `country_value(key, code)`
(`test_only_in_is_registered` fails until then).

Country-scoped (40): `alerts.baseline_offset_min`, `alerts.suppress_delta_abs`, `algo.expiry_check_time`, `algo.expiry_ntm_buffer_pct`, `compliance.algo_id`, `connections.price_account`, `connections.sparkline_account`, `expiry.auto_close_before_close_min`, `expiry.close_hold_minutes`, `expiry.close_intrinsic_min_slack_pct`, `expiry.close_intrinsic_slack_pct`, `expiry.close_marketable_attempts`, `expiry.close_max_through_pct`, `expiry.close_one_sided_max_pct`, `expiry.cycle1_chase_tier`, `expiry.cycle2_chase_tier`, `expiry.cycle2_hold_minutes`, `expiry.cycle2_place_before_close_min`, `expiry.deadman_after_cycle_start_min`, `expiry.devolve_backfill_after_close_min`, `expiry.freeze_qty_by_underlying`, `expiry.itm_buffer_pct`, `expiry.itm_buffer_pct_overrides`, `expiry.latest_release_before_close_min`, `expiry.post_close_report_after_min`, `expiry.post_close_report_window_min`, `expiry.preclose_alert_before_close_min`, `expiry.readiness_check_after_open_min`, `expiry.readiness_check_window_min`, `expiry.release_halt_check_before_close_min`, `expiry.urgent_alert_before_close_min`, `hold.expiry_close_released`, `market.bellwether_symbols`, `market.claude_primary_enabled`, `market.claude_wait_until_ist`, `market.extra_trading_days`, `market_lifecycle.settled_offset_min`, `orders.default_account`, `performance.close_summary_offset_min`, `performance.open_summary_offset_min`.

Global (98): `alerts.cooldown_minutes`, `alerts.fire_at_window_sec`, `alerts.max_underlyings_per_alert`, `alerts.rate_window_min`, `alerts.show_rate_in_static_alerts`, `alerts.show_underlying_breakdown`, `alerts.summary_show_underlying_breakdown`, `alerts.suppress_delta_pct`, `alerts.urgent_repeat_count`, `algo.aggression_step`, `algo.chase_interval_seconds`, `algo.chase_rejection_backoff_seconds`, `algo.default_target_pct`, `algo.max_attempts`, `audit.log_failed_mutations`, `auth.enforce_password_standard`, `connections.retry_count`, `debug.ohlcv_trace`, `execution.default_agent_trade_mode`, `execution.dev_active`, `genai.backup_base_url`, `genai.backup_model`, `genai.backup_provider_enabled`, `genai.backup_timeout_s`, `genai.fallback_model`, `genai.thinking_budget`, `hedge_proxies.regression_enabled`, `hedge_proxies.regression_max_age_days`, `hedge_proxies.regression_window_days`, `hold.agent_close_auto_release_poll_seconds`, `kite_ticker.all_down_watchdog_seconds`, `kite_ticker.swap_cooldown_seconds`, `kite_ticker.unhealthy_threshold`, `log.db_min_level`, `log.retention_days`, `logging.console_log_level`, `logging.error_log_level`, `logging.file_log_level`, `mcp.audit_retention_days`, `notifications.agent_alerts_enabled`, `notifications.email_enabled`, `notifications.genai_enabled`, `notifications.market_feed_enabled`, `notifications.market_summary_enabled`, `notifications.monthly_statement_email`, `notifications.telegram_enabled`, `notifications.visitor_report_enabled`, `orders.open_order_watchdog_seconds`, `orders.order_poll_seconds`, `orders.postback_require_token`, `perf.executor_queue_depth`, `perf.slow_call_ms`, `perf.slow_route_ms`, `perf.window_minutes`, `perf_snapshot.runtime_enabled`, `perf_snapshot.runtime_timeout_s`, `performance.refresh_interval`, `polling.book_closed_ms`, `polling.book_live_ms`, `polling.idle_timeout_min`, `polling.slow_ms`, `polling.trade_fill_poll_seconds`, `preflight.enforce_margin_dhan`, `preflight.enforce_margin_groww`, `preflight.margin_blocks_placement`, `pulse.tick_interval_ms`, `quote.cached_first_s`, `quote.stale_max_s`, `replay.auto_stop_minutes`, `replay.max_days`, `retention.admin_email_events_days`, `retention.algo_events_days`, `retention.algo_order_events_days`, `retention.audit_log_days`, `retention.auth_tokens_days`, `retention.impersonation_events_days`, `retention.list_funds_hard_cap`, `retention.perf_snapshots_days`, `retention.visitor_log_days`, `simulator.auto_stop_minutes`, `simulator.block_during_market_hours`, `simulator.chase_max_attempts`, `simulator.default_force_close_on_timeout`, `simulator.default_iterations`, `simulator.default_max_minutes`, `simulator.default_rate_ms`, `simulator.default_regimes`, `simulator.default_seed_mode`, `simulator.default_spread_pct`, `simulator.iteration_retention_days`, `simulator.notify_during_run`, `simulator.positions_every_n_ticks`, `templates.wing_max_spread_pct`, `ui.ltp_flash_pct`, `visitors.ignore_companies`, `visitors.ignore_ips`, `visitors.report_time_ist`, `visitors.retention_days`.
