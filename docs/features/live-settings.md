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

## Service registry

`settings_live.SERVICES` is the one table of services that do not simply read a value at use
time.

| Service | Keys | How it takes a change |
|---|---|---|
| open-order-watchdog | `orders.open_order_watchdog_seconds`, `polling.slow_ms` | restart |
| order-poll | `orders.order_poll_seconds`, `performance.refresh_interval` | restart |
| trade-fill-poll | `polling.trade_fill_poll_seconds` | restart |
| agent-close-auto-release | `hold.agent_close_auto_release_poll_seconds` | restart |
| performance-refresh | `performance.refresh_interval` | re-times its wait (a restart would repeat alerts and summaries) |
| expiry-check | `algo.expiry_check_time` | recomputes its target |
| visitor-report | `visitors.report_time_ist` | recomputes its target; a report day is not sent twice |
| market-cycle | `market.*`, `genai.*`, `notifications.*`, `execution.dev_active` | heartbeat runs at once (a restart would cancel running tasks) |

A restart happens only at the loop's idle point, never during a pass, so an order, chase or
send is not cut. Saves made during a pass are remembered; several saves give one restart. A
service that fails after a restart is logged (`[BG-CRASH]`) and retried after 60 s by the same
supervisor as at boot; the others are not affected. The connection service has no restart
entries: its keys are read at use time, and broker sessions are never restarted.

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
- `connections.sparkline_account` does not move a connected ticker; it applies at the next
  ticker (re)connect. `connections.price_account` applies to the next broker lookup.
- `algo.default_target_pct`, `ui.ltp_flash_pct` and `compliance.algo_id` have no live reader;
  saving them changes nothing (wiring the first would change trading behaviour).
- The old expiry cycle-timing keys are ignored for an exchange whose timing comes from the
  close agent's own parameters.
- Values in `backend_config.yaml` / `secrets.yaml` are not settings and still need a restart.

## Tests

`backend/tests/test_settings_live.py`, `backend/tests/broker/test_conn_settings_sync.py`.
