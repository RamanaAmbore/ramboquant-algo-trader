# Broker layer, connections, ticker, exchange registry

Moved verbatim from CLAUDE.md on 2026-12-15 (see CLAUDE.md "Reference index"). Read when working on this area.

**Priority levels (hard rules, #197)**: levels 1 trading safety, 2 order decision, 3 screens,
4 background (`backend/brokers/priority.py`). "Order priority" means level 1 or 2.
- Every entry point declares its level in `backend/api/priority_levels.py` (route owner or handler,
  background task, market cycle activity). A new one without an entry fails
  `test_priority_entry_points_197.py`. Undeclared at run time: routes 3, tasks 4.
- Every broker call needed to decide on or place an order runs at order priority; cancel, kill, chase
  and agent order actions at level 1 (`safety_priority`, `as_safety`). Simulator and replay agent
  actions stay at 3. Inner marks only raise a level, never lower it.
- On dev (shares prod's conn service, paper only) background tasks and agent actions never go above level 3.
- Alerts: urgent records (ERROR/CRITICAL, action-required, high or critical tier) of a batch are sent
  first, on the alert pool. Browser queues drop routine frames before order events.
- Inside a screen route or task, mark the leaf broker call only (`order_to_thread`, `as_order`). A task
  keeps the level it was created at for life.
- `run_in_executor` / `submit` do not copy the level; `TimedExecutor` (which includes the API's default
  pool) and `bind_priority` carry it.
- The multi-account positions, holdings and margins fan-out never runs below level 3: one fetch serves
  screens and order checks. A higher waiter does not otherwise promote a fetch already queued.
- Choke points: `quote_gateway.order_read` (order quotes), `chase_broker._run` (chase, level 1).

**API order threads**: `order_to_thread` / `run_order` / `run_safety`
(`backend/shared/helpers/order_pool.py`) run order calls on 16 threads for level 2 and 16 for level 1, not
on the default pool. Nothing on those pools may submit to them and wait.

**Order events**: `order_event_queue` is `on_full="keep"`: rows are kept past `max_queue` (10 000) up to
100 000, then dropped with an ERROR. A row the database can never accept (SQLSTATE 22, 23, 54, or a value
the driver cannot encode) is dropped with an ERROR instead of being retried; other errors are retried.
Shutdown drains this queue first and again after the other queues.

**Broker throttle and conn service**: slot times per group are unchanged; only who takes a due slot
differs. Order side (1-2) gets at most 4 slots in a row while 3-4 waits, and inside each side the same
rule applies to 1 against 2 and 3 against 4. With all four waiting, 25 slots go 16 / 4 / 4 / 1. Kite's 1/s
`quote` group is the exception: levels 1 and 2 take turns (10 / 10 / 4 / 1), so a level 2 quote is not held
behind every running chase. A single level 4 call can there wait about 28 s, close to the 30 s conn client
timeout; a second level 4 call queued behind it can exceed the timeout while all levels stay busy. The conn
service runs level 1 and level 2 on separate pools of 16 threads.

**Wire to the conn service**: level in body field `level` / header `X-Ramboq-Level`. Levels 1-2 also
send the old `priority` / `X-Ramboq-Priority` = `order`, which an older conn service understands (dev
shares prod's conn service). A conn service that gets neither uses level 3.

**Wait measurement per priority level**: `backend/shared/helpers/wait_stats.py` counts how long calls
queue, per (resource, level `L1`..`L4`). Measurement only.
- Resources: `limiter:<group>` (broker token buckets; Kite, Dhan and Groww groups of one name share a
  counter), `conn-call-pool`, `conn-book-pool` (positions/holdings/margins reads), `quote-pool`,
  `order-quote-pool`, `chase-pool`, `bg-pool`, `default-pool`, `order-pool`, `safety-pool`, `alert-pool`, `db-pool` (main database engine; API process).
- Fields: `n`, `waited` (over 10 ms), `avg_ms`, `max_ms`, histogram `le_10ms` .. `gt_3s`. Cumulative
  since process start.
- Read: `grep "PERF kind=WAITS"` in the API and conn logs (one line per counter, at most every 15 min);
  `waits` in `GET /api/admin/perf/recent` (API process) and in
  `curl --unix-socket /tmp/ramboq_conn.sock http://localhost/internal/perf` (conn process).
- Not measured: per-call fan-out pools, browser channels, and an agent's wait behind earlier agents in
  one pass.
- Tests: `backend/tests/test_wait_stats_197.py`, `backend/tests/broker/test_wait_stats_conn_197.py`,
  `backend/tests/broker/test_priority_levels_wire_197.py`.

**Market-data broker resolution** — SSOT: `get_market_data_broker()` in `registry.py`. 
Caches via `contextvars.ContextVar` (`_MDB_CTX`) per-request. Selection order: operator pin > 
`broker_accounts.priority` ASC > insertion. Telemetry: `[MARKET-DATA-BROKER]` / `[MARKET-DATA-FALLBACK]`. 
Background pollers resolve fresh (separate asyncio context). Intentionally NOT wired: `get_sparkline_broker()`, 
`get_historical_brokers()` (budget spread). `@for_all_accounts` untouched (per-account fan-out by design).

**Raw broker-DataFrame cache** — `_RAW_CACHE` (30s TTL). `fetch_holdings/positions/margins` 
memoise returns. One broker round-trip per TTL window shared by routes, nav, investor slice. 
`?fresh=1` + postbacks call `_raw_cache_invalidate(key)`.


**Multi-account calls**: `@for_all_accounts` returns list[DataFrame]. Callers use `pd.concat(..., ignore_index=True)`.

**Account masking**: `mask_account(s) → str` (digits → #). Used in all alerts + summaries.

**Account-masking campaign — central log filter, producer fixes, numeric Dhan client_id
(2026-10-24; commits `fbb9b785`, `d67266f2`, `f04437cc`)** — Raw broker account codes must never
reach logs or notifications unmasked. Four parts.
- **Central log filter.** `_AccountMaskFilter`
  ([log_store.py:59](../../backend/shared/helpers/log_store.py#L59)) is attached to the `QueueHandler`
  inside `get_logger()` ([ramboq_logger.py:112](../../backend/shared/helpers/ramboq_logger.py#L112)), so
  console, file, error-file and `log_events` (and the alert pipeline) all get masked text. It also
  masks `exc_text`.
- **CRITICAL alerts match `ERROR_AGENT`.** `tags_for()`
  ([log_store.py:136](../../backend/shared/helpers/log_store.py#L136)) stamps `"error"` on CRITICAL
  records. A CRITICAL record carrying `alert_event` is skipped by `_error_agent_self_alerted()`
  ([event_agents.py](../../backend/api/algo/event_agents.py)), so dedicated CRITICAL agents do not
  double-fire.
- **Producer fixes.** Summary tables in `alert_utils.py` (`_build_funds_rows`,
  `_summary_holdings_rows`, `_summary_positions_rows`, `_partial_outage_warning_lines`) and the MCP
  ping sites in `routes/lab.py` mask before building content. `connections.py` logs Dhan
  token-response status and keys only. (The Bracket/Template/GTT renderers and `template_attach.py`
  catch named here were removed 2026-11; full history: CLAUDE_HISTORY.md.)
  - **Double-mask guard.** `mask_account()` is NOT idempotent. Re-masking `Z1####` yields `Z#####`.
    The `actions_live.py` re-raise sites are left unmasked on purpose, because `chase.py` already
    masked the value upstream. Do not add a second mask at those sites.
- **Numeric Dhan `client_id` (`f04437cc`).** `register_accounts()`
  ([utils.py:243](../../backend/shared/helpers/utils.py#L243)) takes `client_ids` and ALIASES each to its
  account's computed mask (not a new mask from the digits, which would collide). Threaded through
  `connections.py`, `brokers/service/schemas.py` and `brokers/service/routes.py`.
  `_pb_redact_payload_for_log()` in `orders.py` masks the value instead of dropping the key.
  Deploy coupling: takes effect only after a PROD deploy that sets `CONN_TOUCHED`.
- Invariant: a raw broker account identifier, alphanumeric or numeric, never reaches a log file,
  `log_events`, Telegram, ntfy or email unmasked. Tests: `test_log_store.py` (filter and
  `tags_for`), `test_dhan_numeric_account_mask_2026_10_24.py`.
  Full incident history: CLAUDE_HISTORY.md.

**Singleton Connections** — thread-safe startup init. On `RAMBOQ_USE_CONN_SERVICE=1` populates 
registry with RemoteBroker stubs.

**RemoteBroker.translate_qty** — `RemoteBroker` (active when `RAMBOQ_USE_CONN_SERVICE=1`)
inherits a no-op `translate_qty` from the base class; it MUST override to forward to the
conn service so MCX/NCO contracts→lots translation happens correctly. Fixed 2026-07-15:
`backend/brokers/client/remote_broker.py` delegates via `self._call("translate_qty", ...)`.
Any new broker proxy layer must do the same — failing to do so sends raw contract qty
(e.g. 100 contracts) as 100 lots to the Kite adapter, hitting the 50-lot ceiling.

**Kite REST login hammered `kite.zerodha.com/api/login` for 6+ hours with no cooloff — no cross-call memory after a login failure (2026-11-20; commit `78ee0b1e`)** —
A rejected Kite login was retried on every broker-data request, which kept a provider-side IP block
alive. `KiteConnection` now mirrors `DhanConnection`'s cross-call cooloff.
- **Cooloff state.** `_KITE_LOGIN_COOLOFF_PATH` ([connections.py:80](../../backend/brokers/connections.py#L80)),
  `_login_blocked_until`/`_login_fail_streak` on `KiteConnection.__init__`
  ([connections.py:480-481](../../backend/brokers/connections.py#L480)), persisted to disk and restored on
  boot ([connections.py:515-516](../../backend/brokers/connections.py#L515)). The gate in `get_kite_conn()`
  is at [connections.py:616](../../backend/brokers/connections.py#L616). `_attempt_login_with_cooloff()`
  ([connections.py:659](../../backend/brokers/connections.py#L659)) is the sole place the cooloff is set or cleared.
- **Escalation** 120 s → 240 s → 480 s → 960 s, capped at 1800 s.
- **Short-circuit.** While cooling, `get_kite_conn()` raises with no outbound HTTP call. A still-valid
  cached token is never blocked (the gate sits after `_validate_or_clear_kite_token()`).
- **Chokepoint.** `_kite_or_none()` (`backend/shared/helpers/decorators.py`, used by `@for_all_accounts`)
  calls `get_kite_conn(test_conn=True)` on every fetch, so gating that one call is sufficient.
- Tests: `backend/tests/broker/test_kite_login_cooloff.py` (14 tests) +
  `backend/tests/broker/conftest.py` (autouse fixture isolating the Kite and Dhan cooloff disk paths).
  Pointers: [connections.py:69](../../backend/brokers/connections.py#L69), [connections.py:656](../../backend/brokers/connections.py#L656), [connections.py:434](../../backend/brokers/connections.py#L434), [connections.py:80](../../backend/brokers/connections.py#L80), [connections.py:480-481](../../backend/brokers/connections.py#L480), [connections.py:515-516](../../backend/brokers/connections.py#L515), [connections.py:616](../../backend/brokers/connections.py#L616), [connections.py:659](../../backend/brokers/connections.py#L659), [decorators.py](../../backend/shared/helpers/decorators.py).
- Open, not covered here: ZJ6294's KiteTicker WebSocket rejects reconnects with `403` after the 08:00 IST restart.
  Full incident history: CLAUDE_HISTORY.md.
- Invariant: a connection layer must never retry a non-transient auth failure unconditionally on every
  call. A login failure needs the same cross-call cooldown memory `DhanConnection` already has,
  escalating on repeated failures. The system must not itself become the reason a provider-side
  anomaly or rate-limit block persists.

**Per-account failures degrade one account, never the batch (2026-11-20; six broker-resilience fixes)** —
A single account's failure must degrade only that account, never vanish silently or abort the batch.
- **Ticker failover advances past a dead candidate.** `_first_live_failover_candidate()`
  ([app.py:202](../../backend/brokers/service/app.py#L202)) walks the full list, skipping accounts where
  `_is_login_cooling_off()` ([app.py:176](../../backend/brokers/service/app.py#L176)) is true; it reads
  `KiteConnection.is_login_cooling_off()` ([connections.py:736](../../backend/brokers/connections.py#L736)).
  Failover is attempted from `_attempt_failover_swap()` ([app.py:434](../../backend/brokers/service/app.py#L434)).
  Sort key is `(priority, account_code)` ([app.py:144-147](../../backend/brokers/service/app.py#L144)).
- **The per-account signal survives the conn_service boundary.** `InternalAccountEnvelope`
  ([schemas.py:76](../../backend/brokers/service/schemas.py#L76)) carries `account`, `stale`, `stale_since`
  and `fetch_failed`. `_df_list_to_per_account()` ([routes.py:178](../../backend/brokers/service/routes.py#L178))
  emits one envelope per account, including zero-row failed accounts. `_fetch_per_account()`
  ([sync.py:51](../../backend/brokers/client/sync.py#L51)) rebuilds the same `.attrs` keys that
  `_stale_substitute_frame()` sets in-process ([sync.py:88-105](../../backend/brokers/client/sync.py#L88)).
  The async sibling `backend/brokers/client/api.py` was left untouched.
- **conn_service preloads the DB LKG tier on boot.** `_preload_db_lkg_on_startup()`
  ([app.py:1162](../../backend/brokers/service/app.py#L1162)) calls the same `_preload_db_lkg_cache()`
  ([background.py:2521](../../backend/api/background.py#L2521)), registered in `create_app()`'s startup hooks
  ([app.py:110](../../backend/brokers/service/app.py#L110)).
- **Holdings freezes to LKG on a plain exception.** `_fetch_holdings_local()`'s except block
  ([broker_apis.py:1706-1715](../../backend/brokers/broker_apis.py#L1706)) calls `_lkg_or_fallback("holdings", ...)`.
- **Construction or enrichment errors degrade one account.** `_per_account()` in
  `for_all_accounts` ([decorators.py:202](../../backend/shared/helpers/decorators.py#L202)) wraps `get_broker(acc)`
  in its own try ([decorators.py:208-234](../../backend/shared/helpers/decorators.py#L208)) and returns a
  `fetch_failed` sentinel. `_enrich_holdings` and `_enrich_positions` degrade to `_lkg_or_fallback`
  ([broker_apis.py:1731-1743](../../backend/brokers/broker_apis.py#L1731),
  [:2437-2450](../../backend/brokers/broker_apis.py#L2437)).
- **Disabling the last active account no longer raises `IntegrityError`.** `_seed_db_from_yaml()`
  ([connections.py:2368](../../backend/brokers/connections.py#L2368)), re-run from `_load_active_broker_rows()`
  ([connections.py:2028](../../backend/brokers/connections.py#L2028)), inserts only genuinely new codes
  ([connections.py:2397-2403](../../backend/brokers/connections.py#L2397)).
- **Enable/disable lives in the navbar health popup.** `BrokerHealthBadge.svelte` toggles
  `is_active` ([BrokerHealthBadge.svelte:230-238](../../frontend/src/lib/BrokerHealthBadge.svelte#L230)),
  scoped via `openActivityModal(tab, account)` ([stores.js:1022](../../frontend/src/lib/stores.js#L1022));
  `BrokerAccountHealth.is_active` is at [health.py:779](../../backend/api/routes/health.py#L779).
  - **Never infer enabled state from `state`.** `state` reflects fetch history only; a disabled account
    can show any colour. `is_active` must be read directly
    ([BrokerHealthBadge.svelte:89-104](../../frontend/src/lib/BrokerHealthBadge.svelte#L89)).
- *Complexity helpers.* `_breaker_guard_frame()` ([broker_apis.py:1597](../../backend/brokers/broker_apis.py#L1597)),
  `_interval_gate_frame()` ([:1615](../../backend/brokers/broker_apis.py#L1615)) and `_lkg_or_fallback()`
  ([:1644](../../backend/brokers/broker_apis.py#L1644)) keep the holdings/positions fetchers under the CC gate.
- Tests: `broker/test_watchdog_states.py`; `broker/test_conn_client_degraded_response.py`;
  `broker/test_conn_service_lkg_preload_startup.py`; `broker/test_holdings_r1_substitution.py`;
  `broker/test_token_renewal.py::TestDecoratorGetBrokerResolutionFailureIsolation`;
  `broker/test_positions_r1_substitution.py::TestEnrichmentFailureFreezesToLKG`;
  `broker/test_seed_db_from_yaml.py`.
- Open, not fixed (deferred): a sole healthy Kite account whose WebSocket exhausts its reconnect budget
  is not recovered intraday; the `?fresh=1` and `skip_ltp` paths bypass the closed-hours fallback;
  `holdings.py:_is_full_outage`, `order_release.py:_positions_data_unreliable` and
  `nav.py:_substitute_degraded_frames` still read only top-level `.attrs`. Full incident history: CLAUDE_HISTORY.md.
  Pointers: [app.py:434](../../backend/brokers/service/app.py#L434), [app.py:202](../../backend/brokers/service/app.py#L202), [app.py:176](../../backend/brokers/service/app.py#L176), [connections.py:736](../../backend/brokers/connections.py#L736), [app.py:144-147](../../backend/brokers/service/app.py#L144), [schemas.py:76](../../backend/brokers/service/schemas.py#L76), [routes.py:178](../../backend/brokers/service/routes.py#L178), [sync.py:51](../../backend/brokers/client/sync.py#L51), [sync.py:88-105](../../backend/brokers/client/sync.py#L88), [app.py:1162](../../backend/brokers/service/app.py#L1162), [app.py:110](../../backend/brokers/service/app.py#L110), [background.py:2521](../../backend/api/background.py#L2521), [broker_apis.py:1706-1715](../../backend/brokers/broker_apis.py#L1706), [decorators.py:202](../../backend/shared/helpers/decorators.py#L202), [decorators.py:208-234](../../backend/shared/helpers/decorators.py#L208), [broker_apis.py:1731-1743](../../backend/brokers/broker_apis.py#L1731), [broker_apis.py:2437-2450](../../backend/brokers/broker_apis.py#L2437), [connections.py:2028](../../backend/brokers/connections.py#L2028), [connections.py:2368](../../backend/brokers/connections.py#L2368), [connections.py:2397-2403](../../backend/brokers/connections.py#L2397), [BrokerHealthBadge.svelte:230-238](../../frontend/src/lib/BrokerHealthBadge.svelte#L230), [stores.js:1022](../../frontend/src/lib/stores.js#L1022), [health.py:779](../../backend/api/routes/health.py#L779), [BrokerHealthBadge.svelte:89-104](../../frontend/src/lib/BrokerHealthBadge.svelte#L89), [broker_apis.py:1597](../../backend/brokers/broker_apis.py#L1597), [broker_apis.py:1615](../../backend/brokers/broker_apis.py#L1615), [broker_apis.py:1644](../../backend/brokers/broker_apis.py#L1644). Tests: `broker/test_watchdog_states.py`, `broker/test_conn_client_degraded_response.py`, `broker/test_conn_service_lkg_preload_startup.py`, `broker/test_holdings_r1_substitution.py`, `broker/test_token_renewal.py::TestDecoratorGetBrokerResolutionFailureIsolation`, `broker/test_positions_r1_substitution.py::TestEnrichmentFailureFreezesToLKG`, `broker/test_seed_db_from_yaml.py`, `test_account_stale_semantics.py`.
- Invariant: a per-account failure (login, fetch, enrichment or construction) degrades only that
  account. It must never vanish silently or crash the batch. The conn_service wire must carry the same
  failure signal an in-process call would.

**A blocked Kite login must show red, say why, escalate once and recover on re-enable (2026-11-20)** —
A cooling-off Kite login must never look healthy, its real error must reach the operator, and it escalates once per episode.
- **Health chip stays red.** `_health_heartbeat()` ([app.py:364](../../backend/brokers/service/app.py#L364)) skips the success stamp while `is_login_cooling_off() is True` ([app.py:410-431](../../backend/brokers/service/app.py#L410)). The health payload carries `is_cooling_off`/`blocked_until` via `merge_kite_cooloff_state()` ([broker_apis.py:1280](../../backend/brokers/broker_apis.py#L1280)). `_hlth_resolve_state()` ([health.py:866](../../backend/api/routes/health.py#L866)) returns `red` on `is_cooling_off`.
- **Failed login does not advance the connection timestamp.** `_mark_conn_fresh()` ([connections.py:673](../../backend/brokers/connections.py#L673)) runs only on confirmed success ([connections.py:746](../../backend/brokers/connections.py#L746), [connections.py:760](../../backend/brokers/connections.py#L760)).
- **Zerodha's real error text is captured.** `_extract_http_error_message()` ([connections.py:342](../../backend/brokers/connections.py#L342)) feeds the `[KITE-LOGIN-COOLOFF]` line and the blocked-alert record; the `retry_kite_conn` exhaustion line includes the last exception text ([decorators.py:89-93](../../backend/shared/helpers/decorators.py#L89)).
- **One escalation alert per blocked episode.** At the 1800s cap ([connections.py:846](../../backend/brokers/connections.py#L846)), `_attempt_login_with_cooloff()` logs one ERROR via `_DISPATCH_LOGGER` with `alert_event="broker_login_blocked"`, `self_alerted=True`, `action_required=True`. One-shot flag `_blocked_alert_sent` ([connections.py:539](../../backend/brokers/connections.py#L539)), cleared on next successful login ([connections.py:891](../../backend/brokers/connections.py#L891)).
  - Seeded `BROKER_LOGIN_BLOCKED_AGENT` (slug `broker-login-blocked-alert`, critical tier, [event_agents.py:2856](../../backend/api/algo/event_agents.py#L2856)) renders via `_render_broker_login_blocked` ([event_agents.py:729](../../backend/api/algo/event_agents.py#L729)), not `generic_notice`. `SEED_VERSION` is now 14 ([event_agents.py:2959](../../backend/api/algo/event_agents.py#L2959)).
  - Channels from `_PER_SLUG_OVERRIDES` ([alert_routing.py:55](../../backend/api/algo/alert_routing.py#L55)): Telegram, ntfy urgent, email, all `gate: False`. Deactivating the agent silences this alert (accepted tradeoff, as `app_message.py`).
- **Retries stop for a known cooloff.** `KiteLoginCoolingOff` ([errors.py:47](../../backend/brokers/errors.py#L47)) is raised by the gate in `get_kite_conn()` ([connections.py:755](../../backend/brokers/connections.py#L755)); `retry_kite_conn` makes one attempt and logs DEBUG ([decorators.py:52-69](../../backend/shared/helpers/decorators.py#L52)). Other exceptions keep 3 attempts and an ERROR.
- **Backoff.** `exponential_backoff_seconds()` ([backoff.py:30](../../backend/shared/helpers/backoff.py#L30)) computes `min(base * 2**attempt, cap)`. Login cooloff uses `base=120.0, cap=1800.0` ([connections.py:797](../../backend/brokers/connections.py#L797)); `retry_kite_conn` uses `base=1.0, cap=30.0` ([decorators.py:108](../../backend/shared/helpers/decorators.py#L108)). The base is 1.0, not 2.0 (table-driven parity in [test_backoff.py](../../backend/tests/broker/test_backoff.py)).
- **Registry skips a cooling-off Kite broker.** `PriceBroker._try()` ([registry.py:418-422](../../backend/brokers/registry.py#L418)) checks `_conn.is_login_cooling_off() is True`. Inert under conn_service cutover (`RemoteBroker` stubs have no `_conn`).
- **Funds LKG preload.** `_preload_db_lkg_cache()` ([background.py:2602](../../backend/api/background.py#L2602)) loads `kind='funds'` rows filtered to `exchange='EQUITY'` ([background.py:2698](../../backend/api/background.py#L2698)). Inert today: `daily_snapshot.py` writes both segments under `symbol='__seg__'`, so the writer collapses them. Fix the writer, do not loosen the filter.
- **Audit log decodes gzip.** `_audit_make_send_wrapper()` captures `content-encoding` ([audit.py:277](../../backend/api/audit.py#L277)); `_audit_decode_body()` ([audit.py:291](../../backend/api/audit.py#L291)) gunzips before parsing.
- **NAV flags a disabled account as understated.** `_resolve_conn_keys()` ([nav.py:547](../../backend/api/algo/nav.py#L547)) cross-references the `broker_accounts` table; `_resolve_inactive_db_accounts()` ([nav.py:600](../../backend/api/algo/nav.py#L600)) keys on `BrokerAccount.is_active.is_(False)`.
- **Re-enable forces a books refresh.** `update_account()` ([brokers.py:549](../../backend/api/routes/brokers.py#L549)) detects False-to-True ([brokers.py:568](../../backend/api/routes/brokers.py#L568)) and spawns `_force_refresh_one_account_after_reenable()` ([brokers.py:270](../../backend/api/routes/brokers.py#L270)). It refreshes all accounts, bypassing the closed-hours gate; one-shot, not polling.
- **Confirm modal.** `BrokerHealthBadge.svelte` ([:383](../../frontend/src/lib/BrokerHealthBadge.svelte#L383)) uses `ConfirmModal` pinned to `--z-confirm-over-drawer` = 20050 ([app.css](../../frontend/src/app.css#L321)).
- **Stale health poll note.** `_pollBrokerHealth()` ([stores.js:1463](../../frontend/src/lib/stores.js#L1463)) keeps last-good accounts and sets `pollStale`; footer `.bh-footer-stale` ([BrokerHealthBadge.svelte:366-371](../../frontend/src/lib/BrokerHealthBadge.svelte#L366)).
- **"Invalid `api_key` or `access_token`" is an auth failure.** Classifier list in [auth_error.py:22](../../backend/shared/helpers/auth_error.py#L22); recorded as `auth_fail`.
- Deploy coupling: `connections.py`, `registry.py`, `errors.py`, `broker_apis.py` and conn_service files take effect only after a PROD deploy that sets `CONN_TOUCHED`. Open: no located Playwright spec for the `ConfirmModal` swap or stale-poll footer.
- Tests: `broker/test_backoff.py`; `broker/test_kite_login_cooloff.py`; `broker/test_kite_login_error_message.py`; `broker/test_broker_login_cooloff_surface.py`; `broker/test_funds_lkg_preload.py`; `test_broker_login_blocked_alert.py`; `test_health_login_cooloff_override.py`; `test_audit_gzip_encoding_fix.py`; `test_nav_resolve_conn_keys_db_crossref.py`; `test_broker_update_account_force_refresh.py`.
  Pointers: [app.py:364](../../backend/brokers/service/app.py#L364), [app.py:410-431](../../backend/brokers/service/app.py#L410), [broker_apis.py:1280](../../backend/brokers/broker_apis.py#L1280), [broker_apis.py:1332](../../backend/brokers/broker_apis.py#L1332), [health.py:866](../../backend/api/routes/health.py#L866), [connections.py:673](../../backend/brokers/connections.py#L673), [connections.py:746](../../backend/brokers/connections.py#L746), [connections.py:760](../../backend/brokers/connections.py#L760), [connections.py:342](../../backend/brokers/connections.py#L342), [decorators.py:89-93](../../backend/shared/helpers/decorators.py#L89), [connections.py:846](../../backend/brokers/connections.py#L846), [connections.py:539](../../backend/brokers/connections.py#L539), [connections.py:891](../../backend/brokers/connections.py#L891), [event_agents.py:2856](../../backend/api/algo/event_agents.py#L2856), [event_agents.py:729](../../backend/api/algo/event_agents.py#L729), [event_agents.py:2959](../../backend/api/algo/event_agents.py#L2959), [alert_routing.py:55](../../backend/api/algo/alert_routing.py#L55), [errors.py:47](../../backend/brokers/errors.py#L47), [connections.py:755](../../backend/brokers/connections.py#L755), [decorators.py:52-69](../../backend/shared/helpers/decorators.py#L52), [backoff.py:30](../../backend/shared/helpers/backoff.py#L30), [connections.py:797](../../backend/brokers/connections.py#L797), [decorators.py:108](../../backend/shared/helpers/decorators.py#L108), [registry.py:418-422](../../backend/brokers/registry.py#L418), [background.py:2602](../../backend/api/background.py#L2602), [background.py:2698](../../backend/api/background.py#L2698), [audit.py:277](../../backend/api/audit.py#L277), [audit.py:291](../../backend/api/audit.py#L291), [nav.py:547](../../backend/api/algo/nav.py#L547), [nav.py:600](../../backend/api/algo/nav.py#L600), [brokers.py:549](../../backend/api/routes/brokers.py#L549), [brokers.py:568](../../backend/api/routes/brokers.py#L568), [brokers.py:270](../../backend/api/routes/brokers.py#L270), [BrokerHealthBadge.svelte:383](../../frontend/src/lib/BrokerHealthBadge.svelte#L383), [app.css:321](../../frontend/src/app.css#L321), [stores.js:1463](../../frontend/src/lib/stores.js#L1463), [BrokerHealthBadge.svelte:366-371](../../frontend/src/lib/BrokerHealthBadge.svelte#L366), [auth_error.py:22](../../backend/shared/helpers/auth_error.py#L22). Tests also: `test_health_login_cooloff_override.py`, `broker/test_kite_login_error_message.py`.
- Invariant: a blocked login is never shown as healthy, and its real cause reaches the operator. It
  escalates once per episode through a dedicated, routed alert. Retries never hammer a known cooloff.
  A re-enabled account is refreshed on the spot. A funds or margins gap is always reported, never
  silently passed as current.
  Full incident history: CLAUDE_HISTORY.md.

**`secrets.yaml` edits to an existing broker account are a silent no-op — the database is the live source of truth for credentials (2026-11-20)** —
For an account that already has a `broker_accounts` row, `secrets.yaml` is read only for first-time seeding; edits there do nothing.
- Live credentials are decrypted from the row: `_build_kite_conn()` ([connections.py:2428](../../backend/brokers/connections.py#L2428)) via `_load_active_broker_rows()` ([connections.py:2225](../../backend/brokers/connections.py#L2225)). `_seed_db_from_yaml()` ([connections.py:2565](../../backend/brokers/connections.py#L2565)) inserts only codes absent from the table.
- Rotate existing-account credentials with `PATCH /api/admin/brokers/{account}` ([brokers.py](../../backend/api/routes/brokers.py)) or the `/admin/brokers` UI. Secrets that cannot live in the DB (`db_user`/`db_password`, `admin_password`, `cookie_secret`, third-party/SMTP/Telegram/ntfy keys, MCP and postback tokens) stay in `secrets.yaml`.
- Drift check: `run_credential_drift_check()` ([`credential_drift_check.py`](../../backend/brokers/credential_drift_check.py)) runs at `conn_service` startup via `_check_credential_drift_on_startup()` ([`service/app.py`](../../backend/brokers/service/app.py)). It logs a WARNING `[CREDENTIAL-DRIFT]` per account per field on a YAML/DB mismatch, never the raw secret, and never raises or auto-corrects. Low-entropy secrets (Dhan trading PIN, `totp_token`) are excluded. Tests: `backend/tests/broker/test_credential_drift_check.py` (14 cases).
  Pointers: [connections.py:2105](../../backend/brokers/connections.py#L2105), [connections.py:2225](../../backend/brokers/connections.py#L2225), [connections.py:2428](../../backend/brokers/connections.py#L2428), [connections.py:2565](../../backend/brokers/connections.py#L2565), [`service/app.py`](../../backend/brokers/service/app.py), [brokers.py](../../backend/api/routes/brokers.py), [`credential_drift_check.py`](../../backend/brokers/credential_drift_check.py).
- Invariant: for an existing broker account, the `broker_accounts` row is authoritative for credentials.
  A `secrets.yaml` change to that account is not applied and must never be assumed to be. The
  seed step only ever inserts codes absent from the table.
  Full incident history: CLAUDE_HISTORY.md.

**Re-enabling a connection during closed hours also refreshes the frozen snapshot, not just the live cache (2026-11-20)** —
The closed-hours routes read only `daily_book`, so a re-enable's live refresh was invisible while the market stayed closed.
- `snapshot_daily_book()` ([`daily_snapshot.py:1389`](../../backend/api/algo/daily_snapshot.py#L1389)) takes `accounts: Optional[list[str]] = None`. `_force_refresh_one_account_after_reenable()` ([`brokers.py`](../../backend/api/routes/brokers.py)) then calls `_last_completed_trading_session_date()` (floor-walk, never a weekend/holiday date), `_daily_book_row_exists()` (skip-write guard) and `_snapshot_books_if_closed()`, which gates on `snapshot_gate._any_segment_open()`, the same function the route gate uses. It writes with `market_open=False` and no `settled` kwarg.
- `_fetch_account_data` calls raw `broker.holdings()`/`broker.positions()`, never the LKG wrappers, so a failure returns `[]` and cannot launder stale data under a fresh timestamp. The refresh task is held in a module-level set so GC cannot drop it.
- Open, not fixed: the holdings closed-hours gate checks NSE only, so an account re-enabled in the 15:30–23:30 weekday window (MCX open) may still show stale holdings.
- Lives in the main API process; a normal API-only deploy picks it up (no `CONN_TOUCHED`).
- Tests: `test_broker_update_account_force_refresh.py` (`TestLastCompletedTradingSessionDate`, `TestDailyBookRowExists`, `TestSnapshotBooksIfClosed`), `test_daily_snapshot.py` (`TestSnapshotDailyBookAccountsScoping`).
  Pointers: [`daily_snapshot.py:1389`](../../backend/api/algo/daily_snapshot.py#L1389), [`brokers.py`](../../backend/api/routes/brokers.py), `background.py:_task_closed_hours_refresh`, `background.py:_pcf_eod_already_fired_today`, `snapshot_gate._any_segment_open()`.
- Invariant: re-enabling a connection during closed hours produces one new `daily_book` row for that
  one account, dated the last real completed trading session — never a weekend/holiday date, never
  touching any other account's snapshot, and never written twice for the same session.
  Full incident history: CLAUDE_HISTORY.md.


**Staleness indicator freeze rule — any degraded/failed fetch must freeze to last-known-good** (2026-09) — A degraded or failed broker fetch shows the last-known-good value with explicit staleness marking, never a silent 0/blank.
- Backend: `sync.py:_failed_sentinel()` (lines 42–48) and the `payload.errors` check (lines 77–82) in `backend/brokers/client/sync.py:_fetch_per_account`; `backend/api/routes/positions.py:_is_positions_outage()` (lines 625–651); `_accounts_flagged_stale()` (lines 654–677) feeding `PositionsResponse.stale_accounts`.
- Frontend: `dataStore.svelte.js` (line 135) `meta` extractor; stale rows use `row-account-stale` (app.css:819–831) and the `STALE@HH:MM` badge (pulseColumns.js:417).
- Invariant: any response carrying `stale_accounts` or `source='snapshot-fallback'` is never written to Tier 2 (localStorage) to prevent next page load from poisoning the cache with a masked-failure value. See memory `feedback_market_close_snapshot`.


**Broker auth health badge** — `BrokerHealthBadge.svelte` (admin/designated navbar, polls 30s 
via `visibleInterval`). State: green (last_good < 5min), amber (stale), red (last_fail > last_ok). 
Worst state drives color. Click opens per-account modal.

**Ticker idle badge on non-trading days — status-only refresh (2026-10-24; commits `0410c7e3`, `a252883c`)** — The idle badge must show a confirmed closed day as idle at any hour, without ever connecting.
- `_ticker_calendar_refresh_idle_status(today)` ([background.py:3980](../../backend/api/background.py#L3980)) takes no `do_connect` parameter and runs from the ticker-watchdog loop. `_snapshot_stop_ticker()` ([background.py:3315](../../backend/api/background.py#L3315)) clears the connected flag in a `finally` ([:3363](../../backend/api/background.py#L3363)) at the 23:31 stop.
- `brokerAccountDisplayState(state, tickerIdle)` ([brokerHealthState.js:116](../../frontend/src/lib/data/brokerHealthState.js#L116)) keeps red > idle > amber > green.
- Invariant: a closed-day idle state comes from the calendar at any hour. A connected or failed
  account is never displayed as idle.
- Invariant: a stopped ticker is never reported as connected.
  Tests: `backend/tests/test_ticker_calendar_gate.py`, `frontend/src/lib/__tests__/data/brokerHealthState.test.js`.
  Pointers: [background.py:3764](../../backend/api/background.py#L3764) (`_TICKER_CALENDAR_STATE`), [background.py:3980](../../backend/api/background.py#L3980), [background.py:3315](../../backend/api/background.py#L3315), [background.py:3363](../../backend/api/background.py#L3363), [brokerHealthState.js:116](../../frontend/src/lib/data/brokerHealthState.js#L116).
  Full incident history: CLAUDE_HISTORY.md.


**Conn-service tick forwarder — nightly stop/restart fixed (2026-10-19, commit 7bf11fac)** — In conn-service
mode the local `MmapTickReader` forwarder was stopped at 23:31 and never revived, so LTP froze while Chg% moved.
The stop and unsub paths are now no-ops in this mode; the 08:00 restart calls `check_and_heal()`
([`mmap_ticker.py:160`](../../backend/brokers/mmap_ticker.py#L160)), which restarts a dead or done poll task and logs
`[MMAP-WATCHDOG]`. `start()` and `ensure_started()` ([`mmap_ticker.py:133`](../../backend/brokers/mmap_ticker.py#L133), [`:156`](../../backend/brokers/mmap_ticker.py#L156)) restart a done-but-non-None task. The 23:31 `_snapshot_stop_ticker()` ([`background.py:2972`](../../backend/api/background.py#L2972)) and 08:00 `_snapshot_restart_ticker()` ([`background.py:3002`](../../backend/api/background.py#L3002)) are the callers. The three `hasattr()` sites branch on `is_cutover_on()` ([`client/__init__.py:32`](../../backend/brokers/client/__init__.py#L32)),
and `_task_ticker_watchdog` ([`background.py:5698`](../../backend/api/background.py#L5698)) calls `check_and_heal()` every 30s.
Freshness keys off `lastLiveTickAt` ([`quoteStream.js:54`](../../frontend/src/lib/data/quoteStream.js#L54)); the amber
`TICKS STALE` badge is driven by `tickStaleness.svelte.js` ([line 52](../../frontend/src/lib/data/tickStaleness.svelte.js#L52)) and
[`RefreshButton.svelte:485`](../../frontend/src/lib/RefreshButton.svelte#L485).
Invariant: a local forwarder stopped by a scheduled job must have a restart path that calls a method which actually exists, and any freshness indicator must key off delivered ticks, never poll activity.
Full incident history: CLAUDE_HISTORY.md.

**Closed-window broker calls gated; nightly WebSocket cycle in conn_service (2026-10-28)** — Closed-window
loops (`_task_order_poll` [order_poll.py:296](../../backend/api/algo/order_poll.py#L296), plus the
GTT and order-route paths in [orders_gtt.py](../../backend/api/routes/orders_gtt.py) and
[orders_helpers.py](../../backend/api/routes/orders_helpers.py)) skip broker calls via a cached
clock-plus-calendar check. `is_any_segment_open_cached()` ([market_status.py:350](../../backend/api/background_tasks/market_status.py#L350))
reads `_MARKET_STATUS_CACHE` ([market_status.py:135](../../backend/api/background_tasks/market_status.py#L135)),
resolved once per IST day by `_resolve_market_status_today()` ([market_status.py:243](../../backend/api/background_tasks/market_status.py#L243));
the per-segment variant is `is_segment_open_cached()` ([market_status.py:301](../../backend/api/background_tasks/market_status.py#L301)).
Call site: `_task_order_poll` ([order_poll.py:339](../../backend/api/algo/order_poll.py#L339)).
Closed-hours funds are not polled: the funds cache entry is retained across the close, so the last
pre-close value (or an `empty-cross-session` stale response, see [ADMIN_GUIDE](../guides/ADMIN_GUIDE.md))
is served. The 30-min closed-hours refresh (`_task_closed_hours_refresh`,
[lifecycle.py:51](../../backend/api/background_tasks/lifecycle.py#L51)) busts the raw broker caches
(positions, holdings, margins) and the API positions and holdings entries; it never invalidates `funds`.
`_snapshot_stop_ticker()` ([session_cycle.py:192](../../backend/api/background_tasks/session_cycle.py#L192)) marks idle at 23:31 in a `finally`.
Conn_service's upstream KiteTicker disconnects at MCX close+1 min and reconnects at the next open (default 08:00), both read from
`exchange_schedule` via `resolve_mcx_gate_bounds(today)` ([calendar_gate.py:167](../../backend/brokers/service/calendar_gate.py#L167)),
read by `_read_exchange_schedule_rows_async()` ([broker_apis.py:3237](../../backend/brokers/broker_apis.py#L3237)). Fallback is the
byte-identical 08:00 / 23:30 bounds and is never cached. `ticker_quiet_window_now()` ([calendar_gate.py:257](../../backend/brokers/service/calendar_gate.py#L257)),
`_ticker_quiet_window_now()` ([service/app.py:794](../../backend/brokers/service/app.py#L794)), `_task_daily_ticker_cycle()` ([service/app.py:964](../../backend/brokers/service/app.py#L964)),
`_restart_ticker_for_new_day()` ([service/app.py:872](../../backend/brokers/service/app.py#L872)), `_ticker_watchdog` phase 1 ([service/app.py:565](../../backend/brokers/service/app.py#L565))
and the boot connect ([service/app.py:262](../../backend/brokers/service/app.py#L262)) gate on the quiet window. The nightly cycle uses
`TickerManager.disconnect_keep_reactor()` ([kite_ticker.py:758](../../backend/brokers/kite_ticker.py#L758)) and `restart()` ([kite_ticker.py:832](../../backend/brokers/kite_ticker.py#L832)).
Invariant: a closed-window broker call is skipped by a cached clock-plus-calendar check that fails open. A scheduled nightly action never calls `reactor.stop()`. The quiet window is computed from the clock plus the DB calendar (`exchange_schedule`), never stored and never hardcoded.
Tests: `backend/tests/broker/test_ticker_daily_cycle_restart_resiliency.py` (`test_non_zero_width_mcx_override_shifts_the_window`, `test_db_error_falls_back_to_default_never_earlier`).
Full incident history: CLAUDE_HISTORY.md.


**WebSocket subscription** — `MODE_LTP`, event-driven push. All brokers (Kite, Dhan, Groww) use the **same KiteTicker WebSocket** — there is no Dhan or Groww WebSocket. LTP for Dhan/Groww positions is delivered via KiteTicker after the instrument token is resolved from (tradingsymbol, exchange). **Critical: always use `subscribe_with_sym([(token, symbol)])` to subscribe**, not bare `subscribe([token])`** — bare subscriptions never populate the ticker's `_token_to_sym`/`_sym_to_token` mapping, causing every tick to publish with `sym=""` and be silently dropped by symbol-keyed frontend consumers until the next 5-min background cycle rediscovers the instrument. New instrument from order fill: use `_subscribe_filled_pairs()` helper (`backend/api/routes/orders.py`) to resolve (symbol, exchange) to instrument token and subscribe immediately — this canonical path now covers Kite/Dhan/Groww postbacks, admin reconcile sweep, open-order watchdog, and chase's terminal-fill detection. Full design: memory `project_websocket_design`.

**Dhan/Groww order detection** — Fill detection relies on broker webhooks + periodic book poll. Kite webhooks are reliable. Dhan webhook (`/dhan_postback`) must be manually configured in the Dhan partner dashboard — if not configured, fills are detected only at the next 5-min `_task_performance` poll. Groww webhook support is uncertain (Groww may not send postbacks). Verify Dhan webhook URL is set to `https://ramboq.com/api/orders/dhan_postback` in Dhan's partner portal before relying on immediate fill detection. The 5-min book poll is the guaranteed backstop for all brokers.

**Postback authentication (2026-09)** — `/dhan_postback` and `/groww_postback` (`backend/api/routes/orders.py`) verify a shared-secret `?token=` via `_pb_verify_shared_token()` (secrets `dhan_postback_token` / `groww_postback_token`). Dhan and Groww do not sign payloads; Kite's HMAC check is `orders_postback.py:_pb_verify_signature`. The broker partner dashboards must carry `?token=<secret>` on each webhook URL. `_pb_fallback_lookup_row` narrows the account-less Groww fallback to accounts on the same broker via `_broker_id_for()`.
Invariant: a missing postback secret fails open and logs one CRITICAL per broker per process start, so the gap is never silent.


**Canonical exchange registry — one SSOT for all 8 exchanges, and a live BCD preflight safety gap closed
(2026-12-09; Sprint 0+1 of [BACKLOG_COUNTRY_CODE_EXCHANGE.md](../../docs/audits/BACKLOG_COUNTRY_CODE_EXCHANGE.md);
uncommitted on `workshop`)** — Before this, the same exchange facts were hand-copied across five sets, and
two had drifted from reality.
- **Registry.** [backend/shared/exchanges.py](../../backend/shared/exchanges.py): frozen
  `ExchangeSpec(code, segment, is_fo, is_commodity)` ([:59](../../backend/shared/exchanges.py#L59)) and one
  `_REGISTRY` row each for NSE, BSE, NFO, BFO, CDS, BCD, MCX and NCO ([:80-89](../../backend/shared/exchanges.py#L80)).
  The module has zero backend-internal imports, because `base.py` loads inside `ramboq_conn` as well as
  `ramboq_api`. It has no `country` field yet (Sprint 3).
- **Derived views.** `ALL_EXCHANGES` ([:97](../../backend/shared/exchanges.py#L97)): all 8.
  `FO_EXCHANGES` ([:103](../../backend/shared/exchanges.py#L103)): 6, `{NFO, BFO, CDS, BCD, MCX, NCO}`, a strict
  subset of ALL because NSE and BSE are cash equity. `COMMODITY_EXCHANGES` ([:107](../../backend/shared/exchanges.py#L107)):
  `{MCX, NCO}`. `segment_for_exchange()` ([:112](../../backend/shared/exchanges.py#L112)).
- **Hardcoded sets replaced.**
  - `orders_helpers.py` `_EXCHANGES` ([:41](../../backend/api/routes/orders_helpers.py#L41)): content unchanged.
  - `instruments.py` `_EXCHANGES` ([:52](../../backend/api/routes/instruments.py#L52)): widened 5 to 8.
  - `orders_place.py` `_FO_EXCHANGES` ([:1108](../../backend/api/routes/orders_place.py#L1108)): content unchanged.
  - `actions_preflight.py` imports `FO_EXCHANGES` ([:9](../../backend/api/algo/actions_preflight.py#L9)).
  - `base.py` `_MCX_EXCHANGES` ([:32](../../backend/brokers/base.py#L32)): content unchanged.
- **Behaviour change 1 — BCD safety gap closed.** The local F&O tuple in `actions_preflight.py` omitted
  `BCD`. `_preflight_validate_lots()`'s G1 lot-multiple and G2 fat-finger 5-lot checks, documented as
  uniform across every F&O exchange, were silently skipped for BCD orders. They now apply. This is on the
  live order path, so deploy smoke should place one BCD order and one normal F&O order.
- **Behaviour change 2 — instruments cache widened.** `instruments.py` now fetches and serves BFO, BCD
  and NCO alongside the original 5. That is roughly 45% more rows per daily fetch: about 41k extra on top
  of about 91.6k, and NCO alone is about 29.8k, comparable to CDS. The frontend caches in IndexedDB, so
  there is no localStorage quota risk, but the size increase is real.
- **Behaviour change 3 — DSL authoring unlocked.** The `exchange` enum in
  [agent_grammar.yaml](../../backend/config/grammars/agent_grammar.yaml) (`default: NFO` blocks at
  [:1143](../../backend/config/grammars/agent_grammar.yaml#L1143), [:1279](../../backend/config/grammars/agent_grammar.yaml#L1279),
  [:1549](../../backend/config/grammars/agent_grammar.yaml#L1549)) now lists all 8. The Console compiler in
  `frontend/src/lib/command/grammars/agents.js` rejects values outside that enum, so BFO, BCD and NCO become
  authorable for `place_order`, `order` and `close_position`. The runtime paths already handled them.
  The narrower `expiry_auto_close` enum `[NFO, MCX]` is a separate block and is unchanged.
- **Generated artifacts.** [scripts/generate_exchange_artifacts.py](../../scripts/generate_exchange_artifacts.py)
  `main()` ([:159](../../scripts/generate_exchange_artifacts.py#L159)) writes
  `frontend/src/lib/generated/exchanges.json` (paths at [:63-64](../../scripts/generate_exchange_artifacts.py#L63))
  with keys `all_exchanges`, `fo_exchanges` and `commodity_exchanges`. It also rewrites the 3
  byte-identical enum blocks in the grammar YAML, matched by `_EXCHANGE_ENUM_BLOCK_RE` ([:76](../../scripts/generate_exchange_artifacts.py#L76),
  expected count [:88](../../scripts/generate_exchange_artifacts.py#L88)). The regex anchors on the `default: NFO`
  tail, so the narrower expiry enum is excluded. The script is idempotent. A future 9th exchange needs a
  registry row and a regeneration, with no code change.
- **Drift gate.** `backend/tests/test_exchange_artifacts_drift.py` fails if either generated file disagrees
  with the registry. It runs as a pytest test, not a separate CI or pre-commit hook.
- **Dead plumbing removed.** The `OrderTicket.svelte` exchange `<Select>` was deleted in commit `271713dde`.
  Its props threaded into `OrderKnobsRow.svelte` were dead code, and they and their stale comments are now
  removed. Exchange choice goes through `SymbolPanel`'s symbol search. The consumer swaps in `agents.js`,
  `SymbolPanel.svelte` and `admin/settings/+page.svelte` belong to a separate frontend change, not described here.
- Invariant: one exchange set, one place to add an exchange. No order-path, instrument-search or grammar
  set is hand-maintained. The F&O safety checks cover every F&O exchange in the registry, BCD included.
  Generated artifacts cannot drift silently from the registry.
- Deferred to backlog S2-S9. Still open: no `country` field, segment-map consolidation partly done (2026-12-14, `e6cc00a4b`, see the 2026-12-14 registry rollout
  entry below). One literal copy remains, located by grep and not confirmed against the commit's own
  list: [daily_snapshot.py:130](../../backend/api/algo/daily_snapshot.py#L130) — `actions_preflight.py`'s own
  copy (`_EXCHANGE_SEGMENT`) was replaced by `segment_for_exchange()` on 2026-12-14 (commit `cc39369d8`,
  see the chain-quotes/CDS-BCD-margin-wallet entry below) — no timezone columns, no namespaced
  `market_segments`, no holiday country-keying, no frontend timezone parameterization.
- Tests: `backend/tests/test_exchanges_registry.py` (registry shape, FO includes BCD, ALL is 8, and
  `TestBcdPreflightSafetyGapClosed` at [:190](../../backend/tests/test_exchanges_registry.py#L190), with direct
  `_preflight_validate_lots("BCD", ...)` cases) and `backend/tests/test_exchange_artifacts_drift.py`.


**mmap tick reader emitted only the virtual-root alias, so real MCX contract symbols lost live ticks (2026-12-14; commit `7e8a52257`)** —
- **Root cause.** Under `RAMBOQ_USE_CONN_SERVICE=1`, `MmapTickReader` ([mmap_ticker.py](../../backend/brokers/mmap_ticker.py))
  overwrote a token's real symbol with its virtual-root alias (e.g. `CRUDEOIL`) when the alias was
  registered. `_poll_loop` then emitted ONE payload, keyed by the root, and the real tradingsymbol
  (e.g. `CRUDEOIL26DECFUT`) never ticked locally. Consumers keyed by the real symbol fell back to slow REST
  polling. The commit identifies this as the confirmed root cause of "Payoff chart price sometimes stale".
  The in-process `TickerManager` already dual-emitted, as its own comment at
  [mmap_ticker.py:407-419](../../backend/brokers/mmap_ticker.py#L407) records.
- **Fix.** The alias lives in its own dict, `_virtual_root_aliases` ([:85](../../backend/brokers/mmap_ticker.py#L85)).
  `_poll_loop` emits BOTH the real symbol's tick and the alias tick for an aliased token
  ([:438-484](../../backend/brokers/mmap_ticker.py#L438)). A token without an alias still emits one payload. The
  SSE initial-snapshot path, `snapshot()` ([:232-258](../../backend/brokers/mmap_ticker.py#L232)), applies the same
  rule: it keeps the real-symbol entry and adds a `vr_{token}` alias entry alongside it.
- Invariant: under conn-service mode, a token with a virtual-root alias emits both its real tradingsymbol tick
  and its alias tick, on both the poll loop and the SSE snapshot, matching `TickerManager`. An alias never
  replaces the real symbol.
- Tests: `backend/tests/broker/test_mmap_sym_registration.py` (`TestVirtualRootAliasDualEmission`).


**Exchange registry rollout completed: `backend_config.yaml` drift, NCO bucketed as equity, five of seven segment maps consolidated (2026-12-14; commit `e6cc00a4b`)** —
Completes the 2026-12-09 registry rollout above.
- **Live bug, drift.** `backend_config.yaml`'s exchange lists were missing BFO, BCD and NCO. Pre-open LTP
  pinning (see the 2026-10-22 entry) therefore never fired for those three exchanges, silently. The lists are
  now generated from [exchanges.py](../../backend/shared/exchanges.py), and a drift gate fails the suite if they
  disagree.
- **Live bug, segment.** NCO was bucketed as "equity" in three P&L segment-bucketing dicts. All three now use
  one shared helper, `segment_bucket_for_exchange()` ([pnl_history.py:1356](../../backend/api/algo/pnl_history.py#L1356)).
- **Consolidation.** Five of the seven hand-duplicated exchange-to-segment maps now read
  `segment_for_exchange()` ([exchanges.py:131](../../backend/shared/exchanges.py#L131)).
  `_EXCHANGE_TO_SEGMENT` in [agent_engine.py:1301](../../backend/api/algo/agent_engine.py#L1301) derives from the
  registry. The two literal copies that remain are the ones named in the Deferred bullet above.
- Invariant: every exchange-to-segment and exchange-to-P&L-bucket classification reads the registry, or a
  helper built on it. An exchange missing from a generated config list is a test failure, not a silent skip.
- Tests: `backend/tests/test_exchanges_registry.py` (`TestSegmentBucketForExchange`),
  `backend/tests/test_exchange_artifacts_drift.py` (`TestBackendConfigYamlExchangesNotStale`).

**Registry amendments from the 1-week audit (2026-12-15)** — The registry in [exchanges.py](../../backend/shared/exchanges.py) gained `is_commodity_exchange()` ([:119](../../backend/shared/exchanges.py#L119), the single MCX/NCO predicate), `demotion_class` on `ExchangeSpec` with `DEMOTION_CLASSES` generated into `exchanges.json`, and `country`/`currency` per exchange. `daily_snapshot.kite_seg_from_exchange()` now derives `daily_book.segment` from it (NCO becomes `commodity`, BCD `currency`; older rows keep `equity`), and a shared Kite-account filter lives in [kite_accounts.py](../../backend/api/helpers/kite_accounts.py). The `daily_snapshot.py` literal map named as remaining under the 2026-12-09 Deferred bullet was this one and is now registry-derived. Full detail, the Dhan expiry stamping by `RemoteBroker` and its `CONN_TOUCHED` deploy coupling: [symbol-integrity.md](symbol-integrity.md).
- Invariant: `is_commodity_exchange()` is the only MCX/NCO test; no new `("MCX", "NCO")` literal.


**Per-fill trade log `trade_fills` (2026-12-20)** — one append-only row per real broker fill (platform agent, manual-in-platform, or placed directly in the broker app), with origin attribution. Model [models_trade_fills.py](../../backend/api/models_trade_fills.py); writer/origin resolver [algo/trade_fills.py](../../backend/api/algo/trade_fills.py); poll [background_tasks/trade_fill_poll.py](../../backend/api/background_tasks/trade_fill_poll.py); read surface `GET /api/admin/history/trade-fills` ([routes/trade_fills.py](../../backend/api/routes/trade_fills.py), `cap_guard("view_audit")`, `limit` hard-capped at 1000) and MCP `get_trade_fills` ([mcp/trade_fill_tools.py](../../backend/mcp/trade_fill_tools.py), max 500 rows, returns `origin` + `quality`).
- Columns: `broker, account_key, trade_id, order_id, exchange, symbol, product, side, quantity, price, filled_at (broker fill time, tz-aware), session_date (expiry_freeze.session_date_of), origin, algo_order_id (nullable, no FK), source (poll|reconcile|derived_from_order), quality (live|delayed|backfilled), context (JSONB, null for now), captured_at`. `UNIQUE(broker, account_key, trade_id)` with `INSERT ... ON CONFLICT DO NOTHING`; distinct `trade_id`s are distinct partial fills.
- Account key: the MASKED account string, and only for an account registered via `register_accounts()` (a registered mask is provably unique). An unregistered account is not written at all (one throttled masked WARNING per hour): a scalar mask can collide across accounts and `DO NOTHING` would silently drop real fills. The raw id is used in memory to resolve origin and never stored or logged.
- Writer: the `trades()` poll is the live writer for Kite and Dhan (reconcile and Groww derived rows are described below) (no broker-layer change; `broker.trades()` is run in a thread with a 20 s timeout). `orders_postback` never writes fills (it sees only the average price at FILLED, no `trade_id`). Prod only (`is_prod_branch()`, dev shares the prod broker connection), `is_engine_idle()`, closed-hours skip via `is_any_segment_open_cached()` plus ONE sweep on the open-to-closed transition (`trades()` is today-only, so the last cadence window before the final close would otherwise be lost). Cadence `polling.trade_fill_poll_seconds` (default 20, floor 10; registered in `/admin/settings`). After the last segment closes the poll keeps sweeping (up to 7 sweeps, stopping early once no fill is held) so a fill held for the 45 s grace, or a Kite MCX fill whose lot size is not yet resolvable, still lands. One account failing degrades only that account (masked WARNING, exception type only).
- Origin rule (raw account, `mode='live'` AlgoOrder rows of the last 3 days): match the broker order id against `AlgoOrder.broker_order_id`, the chase superseded ids (`superseded_broker_order_ids_json`), and `AlgoOrderEvent.broker_order_id_at_event` (no writer yet, queried anyway). A postback ORPHAN row (`detail` starts `orphan postback from `) resolves `broker-direct`; a row bound by the postback FUZZY fallback (the fallback now appends `[pb-fuzzy-bound]` to `detail`) resolves `unknown`; otherwise `alert_utils.resolve_origin()` names it: `manual` becomes `manual-platform`, any other name `agent:<name>`. No match is `broker-direct`, but only after a 45 s grace for an order id that does not resolve yet, because `broker_order_id` is persisted just after placement and an append-only row could not be corrected later.
- Units: `quantity` is CONTRACTS for both brokers. Kite ships MCX/NCO trade quantity in lots, so the writer multiplies by the lot size (`kite.from_kite_qty`/`get_lot_size`) and defers (never stores) a commodity fill whose lot size is unknown; Dhan's `_normalise_trades` already scales. Timestamps: Kite's naive IST `fill_timestamp` (an offset-less ISO string over the conn-service wire) is localised to IST, then stored UTC.
- Context (`context` JSONB, slice 5): [algo/trade_fill_context.py](../../backend/api/algo/trade_fill_context.py) builds it at insert time from CACHED data only, no broker call and no live fetch: index levels and day change (NIFTY, BANKNIFTY, SENSEX, India VIX; ticker tick vs the last stored `ohlcv_daily` close read `db_only`), the underlying spot, the instrument's tick ltp / positions-cache day change / `quote_single` oi+iv when that 2 s cache is warm, position `before`/`after` for the fill's (symbol, product) from the cached `positions` frame (`peek_stale`, ignored when older than 120 s; fills newer than the frame, in this batch or already stored, are added so the figure is the quantity AT the fill), the newest market report date and the newest 5 headline links. Every key is always present; a cold or stale source is `null`, never a guess. A fill captured more than 60 s after `filled_at` (or with no broker timestamp) is `quality='delayed'` on the ROW and in the context, and the context says `as_of: 'capture'`, with `captured_at` and `fill_lag_s`: its quotes were read after the fill and are not the fill-time quote. `DELAYED_AFTER_S` (60) is the one threshold (it replaced the earlier 180 s row threshold). The context holds no account identifier, raw or masked. A build failure writes the row with `context=null` and one masked WARNING; it never blocks the insert. Tests: `test_trade_fill_context_2026_12_20.py`.
- Reconcile (slice 6): the daily Kite Console tradebook sync is now a RECONCILIATION source. [algo/trade_fill_reconcile.py](../../backend/api/algo/trade_fill_reconcile.py) `reconcile_trade_fills(session_date=None, days=1)` inserts every `broker_pnl_history` tradebook fill missing from `trade_fills` as `source='reconcile'`, `quality='backfilled'`, `context=NULL` (ON CONFLICT DO NOTHING on the shared `(broker, account_key, trade_id)` key). Hook: `trade_fill_poll.start_tasks` also spawns `bg-trade-fill-reconcile` (every 30 min, prod only, `is_engine_idle()` gate); it runs for the last 3 sessions (never reaching back before the first session the live poll wrote; with no poll row yet, only the newest session, so the first prod run is not a bulk historical import) once the Console sync's own `task_markers.kite_console_pnl_sync_last_mtd_end_date` (read by direct SELECT, the sync is a separate subprocess) is newer than `task_markers.trade_fill_reconcile_through`, so `kite_console_pnl_sync.py` and `background.py` are untouched. Verified against prod (read-only, 2026-12-20; the join is on trade_id, and the independent evidence is that Console `order_id` = Kite `exchange_order_id` and price also matched; every `daily_book` trades fill inside a month Console covers was found by trade_id AND exchange order id, none by one and not the other; unmatched ones sit in months Console never synced, e.g. MCX Jun-Aug and part of Sep, NFO Jun-Jul, equity after 09-10): of 995 fills present in both the Console tradebook and the `daily_book` trades snapshot (raw Kite `trades()` rows), `trade_id` joined on 995 and Console `order_id` equalled Kite's `exchange_order_id` on 995; prices equal; Console `quantity` = Kite lots x lot size = CONTRACTS (the unit stored here). Console `order_id` is the EXCHANGE order id, not Kite's `order_id` (poll rows and `AlgoOrder.broker_order_id`), so origin resolves through the `daily_book` trades snapshot's exchange-to-Kite id map; that table keeps ONE trades row per (date, account, symbol), so the map is sparse (a mapped order's other partial fills share it). Unmapped fills: a UNIQUE matching live AlgoOrder (symbol, side, placed within 3 h before the fill) whose remaining quantity budget (order quantity minus its already-stored fills and earlier matches in the run) covers the fill wins, otherwise `unknown`, never a guessed `broker-direct`; a mapped Kite id with no platform order is `broker-direct`. Kite only (Dhan tradebook rows carry no `trade_id`); an account mask that does not unmask to a registered account is skipped and counted. One INFO summary per run (a plain WARNING when it inserted something, meaning the poll had a gap; it never goes through the alert pipeline); the last counts are also in `GET /api/admin/history/trade-fills` as `reconcile` and in the MCP tool output. Tests: `test_trade_fill_reconcile_2026_12_20.py`.
- Groww derived fills (slice 7): Groww has no day-wide trade book and its `orders()` is paginated and throttled, so [algo/trade_fill_derived.py](../../backend/api/algo/trade_fill_derived.py) adds NO broker call: the poll reads the route-level `orders` cache (`peek_stale("orders")`, the shared 15 s snapshot that the UI, order poll and chase refresh) and writes one row per order per cumulative-filled-quantity increase: `trade_id = "<order_id>:<cumulative qty>"`, `quantity` = the increase since the order's stored derived rows, `price` = the order's AVERAGE price (a per-fill price is not available), `source='derived_from_order'`, `filled_at` = the time the increase was OBSERVED in the cache frame (an upper bound; never the order's own timestamp, which for a resting limit order is the placement time). Origin uses the same resolver and grace hold as poll rows; `quality` is `delayed` when the order timestamp or the cache frame is older than 60 s or no timestamp exists; an MCX row with `qty_unverified` (unit unknown) is never stored. These are approximations, never broker trade ids: `GET /api/admin/history/trade-fills` and the MCP tool flag them `derived: true`. Caveat: capture needs something to refresh the orders cache; an increase first seen on a later refresh lands as `delayed`. Tests: `test_trade_fill_derived_2026_12_20.py`.
- Reach: `get_trade_fills` is also in the in-app research chat allow-list (`lab_chat.allowed_mcp_tools` reads `trade_fill_tools.TOOL_NAMES`, because the tool is registered outside `kite_server.py`'s module-level `@app.tool()` functions).
- SSOT: a fill LOG, never a NAV/P&L input. `test_trade_fills_2026_12_20.py` fails if `nav.py`, positions, holdings or snapshot modules reference it.
- Known gaps (audit caveats): Groww has no trade book, so its fills are only DERIVED (see the Groww bullet) and approximate; Kite postbacks do not cover broker-app orders, which is why polling is the writer; Kite `trade_id` is exchange-generated, so cross-exchange uniqueness within one account is assumed, not proven; fills from before this deploy carry no fuzzy marker; GTT/AMO-triggered fills with no platform order land as `broker-direct`; polling does not go through the Dhan poll throttle (`_dhan_next_poll`); a fill is lost only if the poll cannot reach the broker for the whole session (the daily Console reconcile below backfills it, with `context=null`); the `context` snapshot is best-effort (see the Context bullet) and its position before/after is approximate (the cached positions frame can lag the broker frame it was built from). Tests: `test_trade_fills_2026_12_20.py`, `test_trade_fills_read_surface_2026_12_20.py`.
- Invariant: three writers only (`trades()` poll, Console reconcile, Groww derived-from-order), all through `attribute_and_store`; a registered account only; origin is resolved on the raw account before masking, and an unresolved order id is never labelled `broker-direct` before its grace window elapses (reconcile, whose orders are long settled, labels a mapped-but-unmatched order `broker-direct` and an unmapped one `unknown`).

## Hard rules (summary, moved from CLAUDE.md 2026-12-26)

Read these before touching this area; the sections below hold the full mechanism and tests.

- *Account-masking campaign*: a raw broker account identifier, alphanumeric or numeric, never reaches a log file, `log_events`, Telegram, ntfy or email unmasked. Tests: `test_log_store.py` (filter and `tags_for`), …
- *Kite REST login hammered `kite.zerodha.com/api/login` for 6+*: a connection layer must never retry a non-transient auth failure unconditionally on every call. A login failure needs the same cross-call cooldown memory `DhanConnection` already has, …
- *Per-account failures degrade one account, never the batch (2*: a per-account failure (login, fetch, enrichment or construction) degrades only that account. It must never vanish silently or crash the batch. The conn_service wire must carry the same …
- *A blocked Kite login must show red, say why, escalate once a*: a blocked login is never shown as healthy, and its real cause reaches the operator. It escalates once per episode through a dedicated, routed alert. Retries never hammer a known cooloff. A …
- *`secrets.yaml` edits to an existing broker account are a sil*: for an existing broker account, the `broker_accounts` row is authoritative for credentials. A `secrets.yaml` change to that account is not applied and must never be assumed to be. The seed …
- *Re-enabling a connection during closed hours also refreshes*: re-enabling a connection during closed hours produces one new `daily_book` row for that one account, dated the last real completed trading session — never a weekend/holiday date, never …
- *Staleness indicator freeze rule*: any response carrying `stale_accounts` or `source='snapshot-fallback'` is never written to Tier 2 (localStorage) to prevent next page load from poisoning the cache with a masked-failure …
- *Ticker idle badge on non-trading days*: a closed-day idle state comes from the calendar at any hour. A connected or failed account is never displayed as idle.
- *Ticker idle badge on non-trading days*: a stopped ticker is never reported as connected.
- *Conn-service tick forwarder*: a local forwarder stopped by a scheduled job must have a restart path that calls a method which actually exists, and any freshness indicator must key off delivered ticks, never poll …
- *Closed-window broker calls gated; nightly WebSocket cycle in*: a closed-window broker call is skipped by a cached clock-plus-calendar check that fails open. A scheduled nightly action never calls `reactor.stop()`. The quiet window is computed from the …
- *Postback authentication*: a missing postback secret fails open and logs one CRITICAL per broker per process start, so the gap is never silent.
- *Canonical exchange registry*: one exchange set, one place to add an exchange. No order-path, instrument-search or grammar set is hand-maintained. The F&O safety checks cover every F&O exchange in the registry, BCD …
- *mmap tick reader emitted only the virtual-root alias, so rea*: under conn-service mode, a token with a virtual-root alias emits both its real tradingsymbol tick and its alias tick, on both the poll loop and the SSE snapshot, matching `TickerManager`. …
- *Exchange registry rollout completed: `backend_config.yaml` d*: every exchange-to-segment and exchange-to-P&L-bucket classification reads the registry, or a helper built on it. An exchange missing from a generated config list is a test failure, not a …

## Kite login cool-off file (GAP-37, 2026-12-24)

`backend/brokers/cooloff_store.py` owns the file: `update()` read-merge-writes under a flock on a sibling `.lock` and replaces atomically; the file maps `account -> blocked_until` plus an additive `"<account>#streak"`. `KiteConnection._try_restore_token` restores the streak only while the block is active. The market-hours deploy guard (`scripts/deploy_market_guard.py`, GAP-16) warns when a backend deploy lands while a segment is open; `DEPLOY_DEFER_IN_MARKET_HOURS=1` defers the restart (default off).

## Ticker subscriptions survive a restart (#199)

A new conn-service process starts with nothing subscribed. The API cannot be relied on to resend: it skips symbols for which `has_sym()` is True, and a deploy restarts it too. [ticker_subs_store.py](../../backend/brokers/ticker_subs_store.py) keeps the set in `ramboq_ticker_subs.json` under `state_dir()`: the `/internal/ticker/subscribe` route writes it, `_start_kite_ticker` queues it before any connect, and `MmapTickReader.start()` reads the names so restored ticks are not dropped as `[MMAP-MISSING-SYM]` (its `has_sym()` stays False, so callers still subscribe). Only the newest 2000 entries requested within 7 days are restored (Kite's limit is 3000 per connection); a symbol held by two tokens is not named in the API, as the file has no exchange. Tests: `backend/tests/broker/test_ticker_subs_restore.py`.
- Invariant: a conn-service restart resubscribes the previous set without any client request. Only the conn service writes the file.
