# Market windows, holidays, MCX DST, pre-open pin

Moved verbatim from CLAUDE.md on 2026-12-15 (see CLAUDE.md "Reference index"). Read when working on this area.

## Hard rules
- Open or closed, first that applies wins: date row, special session / extra trading day, holiday, weekday hours
  ([`market_status_resolver.py`](../../backend/api/helpers/market_status_resolver.py), [market-status.md](../features/market-status.md)).
  A new reader calls the resolver; it never builds its own calendar check.
- Read the rule before any per-day cache, and never store an override answer in one.
- Settlement cutoffs and previous-close queries do not follow overrides; keep level 2 out of `_effective_gate_rows*`.
- Stored close prices ([price-snapshot.md](../features/price-snapshot.md)): a missed close is filled only before
  08:00 of that exchange's next open day, price only, except that a held book whose close write was missed is
  rewritten whole (quantity, P&L) before 08:00; never overwrite a stored price with a failed or zero fetch.
  Held symbols' previous close stays `daily_book.ltp`. Watchlist, batch-quote and mover rows go through
  `helpers/price_for.py`. F&O (NFO/BFO) is its own family, closing with `derivatives_hours`; the late held-book
  write never runs while any family, F&O included, is open.
- Equity F&O closes later than cash (#140, [market-status.md](../features/market-status.md) "Equity F&O hours"): a contract's close comes from `fo_contract.contract_close_hm()`, never from the exchange close alone; the expiry close cycle anchors on the cash close.
- Analytics price an MCX contract to `fo_contract.mcx_analytics_close_hm()`: agri roots at 17:00 (`market_times.MCX_AGRI_CLOSE`, not confirmed against a live contract), every other root at the DST-aware evening close (#209).

**Schedules and late exchanges (#145)**
- `close_settled` writes the same trading session as its `close`: a close replayed just before the
  session reset settles at once, and a settle whose session has ended is dropped (#164). A restart
  after the reset does not replay a close of the ended session at all.
- The 08:00 previous-close marker and the draft sweep run on NSE open days only, on purpose: on an
  NSE holiday with an MCX evening session neither runs.
- The 15:45 strategy snapshot leaves a strategy for a later poll while one of its open lots is on an
  exchange that still trades (MCX, currency).
- A restart replay of `cds:close` runs until the currency rows are settled after the currency close.
- The daily calendar refresh fetches the `CDS` feed too (the currency lifecycle reads it).

**Holiday calendar** — four-tier read: in-process LRU → module-level TTL → PostgreSQL 
`market_holidays` (daily 05:30 IST refresh, retry 30min until 08:00 IST) → NSE API (cold-boot). 
Empty sets cached; buster = date rollover Tiers 1+2, UPSERT Tier 3.

**Market segments** — blocks carry `sessions: list[{start, end}]` + `evening_open_on_holidays`. 
`is_market_open()` signature unchanged; keyword-only overrides when passed. Open/closed checks go
through `_segment_is_open()` (see the "Market open/close determination" entry under Market daily window).


**Closed-hours route gate** — `closed_hours_or_broker()` in `snapshot_gate.py` CANONICAL gate. 
Invariant: `broker_fn` NEVER called when closed. Returns source tags: `'live'` / `'snapshot'` / 
`'snapshot-fallback'`. Every new data route MUST use. Tests patch `_any_segment_open()`.

**Firm NAV (`/api/auth/firm-nav`, PUBLIC unauthenticated) has the closed-hours gate on every leg (2026-10-30)** —
The public route was triggering a live broker round-trip about every 30s, around the clock, including closed weekends.
- `_fetch_positions_phase` gates on `_any_segment_open()` and falls back to `_fetch_positions_from_snapshot()` (reuses `positions.py:_positions_snapshot()`). `_compute_firm_nav()`'s direct fetch runs only on the branch that consumes it; the closed-branch last-resort broker fallback is lazy (`_auth_nav_legacy_broker_fallback()`).
- Positions use `_any_segment_open()` (NSE+MCX); holdings keep the NSE-only check (equity-only).
- Invariant: no leg of the public firm-NAV call chain may call the live broker while every segment is closed and a real snapshot
  exists; a broker call there is reached only as a genuine last resort, never as the default path.
- Tests: `test_nav_degraded_fetch_freeze.py::TestPositionsPhaseMarketHoursGate`, `test_auth_nav_off_hours_baseline_diff.py`.
  Full incident history: CLAUDE_HISTORY.md.


**Snapshot freshness checker — `check_stale_snapshots.py` config and DSN (2026-10-24; commit `b753b0c8`)** —
The [scripts/check_stale_snapshots.py](../../scripts/check_stale_snapshots.py) freshness check uses `yaml.safe_load()` and URL-quotes `user`/`password` in `_build_dsn()`; the `_SURFACES` nav query uses `NavDaily.as_of_date`.
- Invariant: a freshness check must never classify a config-parse or DSN-construction defect as the
  expected "DB unreachable" exit.
  Tests: `backend/tests/test_check_stale_snapshots_yaml.py`. Full incident history: CLAUDE_HISTORY.md.


**Market daily window** — 08:00–23:31 IST. Ticker stops at 23:31; closed window 23:31→08:00 IST —
routes serve the `daily_book` snapshot only. Settlement snapshots (NON-MCX 15:45, MCX 23:45) write
`ltp` and never touch `prev_close`. The 08:00 reset is the market cycle's `0800-all-open` stage
(`algo/market_cycle_open.py`, NSE market days): `prev_close_marker`, then `draft_sweep`.
`_pcf_transition` is a deliberate no-op (#25 GAP-02/GAP-59): no broker fetch, no `daily_book`
UPDATE, only the marker `task_markers.prev_close_fix_date`, which the daily P&L sync waits for.
The prior session's `daily_book.ltp` stays the canonical prev_close.
`fix_daily_book_prev_close()` has no production caller.
Invariant: a late 08:00 catch-up must never overwrite that day's EOD `ltp`; `_pcf_eod_already_fired_today(today)` enforces this, with a DB-existence fallback on `kind IN ('holdings','positions')`.
Full incident history: CLAUDE_HISTORY.md.

**`close_settled` double-fire on midnight rollover (2026-10-20)** — A bare calendar-date rollover
used to clear `_settled_fired`, re-firing settlement after midnight and writing a second row with a
`prev_close` equal to `ltp`. The rollover reset is deleted; `_hydrate_from_audit()` restores state from
`MarketLifecycleEvent` rows once per process. Pointers: [`market_lifecycle.py:158-173`](../../backend/api/algo/market_lifecycle.py#L158),
[`:203`](../../backend/api/algo/market_lifecycle.py#L203), [`:229`](../../backend/api/algo/market_lifecycle.py#L229),
[`:315`](../../backend/api/algo/market_lifecycle.py#L315), [`daily_snapshot.py:1403-1416`](../../backend/api/algo/daily_snapshot.py#L1403),
[`background.py:3377-3378`](../../backend/api/background.py#L3377); test `test_no_dead_last_seen_date_field`.
Invariant: settlement is re-armed only by the open and close transitions, never by a calendar-date rollover.
Downstream: `positions.py:_positions_snapshot`'s closed-hours qty=0 keep-filter uses a floor-walked
`db.date >= :today_ist` (never bare `now.date()`, never `=`), so flat positions stay visible overnight.
Deploy coupling: ship `5295f432` with `a3a88aac` + `047aaf9e`, `4b2b4f17` with `2220074d`, `2a549a3d` with `8b4f516e`, `0b203d07` with `fdfa37a5`.
Open: the 2026-09-07→09-18 `ltp`/`prev_close` disagreement cluster is not covered by this fix; monitor with the comparison in [`.claude/PLAN.done37.md`](../../.claude/PLAN.done37.md).
Full incident history: CLAUDE_HISTORY.md.


**Market open/close determination — one call path for display routes; order paths prewarmed (2026-10-20)** —
One helper, `_segment_is_open(seg_cfg, now)` ([date_time_utils.py:304](../../backend/shared/helpers/date_time_utils.py#L304))
over `is_market_open()` ([`:217`](../../backend/shared/helpers/date_time_utils.py#L217)), backs the display, status,
quote and movers routes (`/market/status` [routes/market.py:177-178](../../backend/api/routes/market.py#L177),
watchlist movers [routes/watchlist.py:1404-1405](../../backend/api/routes/watchlist.py#L1404)). Gate-shaped dicts keep
their per-date hours in `background.py` (`_perf_probe_open_segments`, `_watchdog_check_market_open`) and
`routes/simulator.py` (`_markets_currently_open`, `_market_hours_block_check`). The holiday evening-open rule
requires `today.weekday() < 5` ([date_time_utils.py:291](../../backend/shared/helpers/date_time_utils.py#L291)).
`_ae_segment_flags` (`agent_engine.py`) is the order-path gate; it threads `sessions=`,
`evening_open_on_holidays=` and `special_sessions=` into `is_market_open()`. `_EXCHANGE_TO_SEGMENT` maps
`NCO` to `"commodity"`, so NCO orders now gate on time.
Invariant: every async caller awaits the special-sessions prewarm before the sync open check, and the caches key on `timestamp_indian()`, never `date.today()`.
- **Order-path status (each line is its own status):** ticket (`_ticket_gate_market_hours_and_align_price()`,
  `routes/orders_place.py`), basket (`routes/orders_basket.py`), chase (`_chase_order_impl()`, `algo/chase.py`)
  and `market_lifecycle.py` `poll()` are **closed**. The lifecycle site awaits `fetch_special_sessions_async(segment["exchange"])`
  directly, because the shared helper resolves through `holiday_exchange`. `run_cycle` and `actions.py`
  `_exchange_gate_passes()` ([actions.py:135](../../backend/api/algo/actions.py#L135)) read the already-built context
  and do not fetch. Template-attach gates went with the **REMOVED — Bracket/Template/GTT (T3.1–T3.4, 2026-11)**.
- **Residual sweep, closed:** `_dry_run_context` (`routes/agents.py`), `_movers_prewarm_special_sessions()`
  (`routes/watchlist.py`), `_qt_prewarm_special_sessions()` (`routes/quote.py`) and `_sim_prewarm_special_sessions()`
  (`routes/simulator.py`) each await their own prewarm before a sync gate. The gates keep their sync signatures.
  `warm_special_sessions_cache()` at startup and after each daily refresh is the backstop.
- **Hardening:** `_fetch_mcx_evening_closed_dates()` (`broker_apis.py`) returns `None` on any failure and the
  upsert runs only on a non-`None` result. `_upsert_mcx_evening_closed_sessions_coro()` skips its reconciliation
  DELETE when the weekday-filtered set (`non_weekend`) is empty but auto-rows exist. Holiday caches key on
  `timestamp_indian()`. Prewarm and cache failures log at WARNING and are never cached, so each poll retries.
  `_ae_segment_flags()` honours special-session overrides (dormant: no live reader of those keys).
  Both `fetch_special_sessions` caches store only successful queries, even an empty result.
- **Known limitation:** same-day edits to `market_special_sessions` apply only after a restart or the 05:30 refresh.
  `exchange_clock`'s DB-schedule open/closed signal (which drives EOD scheduling) is still unreconciled.
- **Dry-run:** `any_market_open=bool(base.get("nse_open")) or bool(base.get("mcx_open"))` in `_dry_run_context()`
  ([routes/agents.py](../../backend/api/routes/agents.py)). It previously read a `segments` key that `_build_context()` never emits.
Full incident history: CLAUDE_HISTORY.md.


**Probe cost — monitor after deploy.** Sites that previously omitted `exchange=` (the simulator
guard and status, the ticker watchdog) can now trigger live Kite-quote probes. `is_trading_day()`
probes only when the calendar says closed (weekend or holiday), the clock is inside 09:00–23:30, and
an exchange is passed ([`date_time_utils.py:140-186`](../../backend/shared/helpers/date_time_utils.py#L140)).
Roughly once a minute per exchange, cached. If this becomes measurable, add a `probe=False`
passthrough to `_segment_is_open()`. **Not implemented.**

**MCX evening-closed holidays (2026-10-20)** — The NSE holiday-master `COM` entries marked "Closed" for
`evening_session` become zero-width `market_special_sessions` rows (`exchange='MCX'`, `source='nse_auto'`), read as
closed all day. `_fetch_mcx_evening_closed_dates()` ([broker_apis.py:3558](../../backend/brokers/broker_apis.py#L3558))
returns `None` on any fetch or parse failure, distinct from an empty result. `_upsert_mcx_evening_closed_sessions_coro()`
([broker_apis.py:3633](../../backend/brokers/broker_apis.py#L3633)) reconciles auto-rows only; operator rows (`source` NULL or
`"manual"`) are never touched. Called from `_task_holiday_refresh()` only on a non-`None` result. Migration
`_migrate_market_special_sessions_source()` ([database.py:842](../../backend/api/database.py#L842)); model comment in `backend/api/models.py` (`MarketSpecialSession`, near L2406). `_fetch_nse_holiday_master_json()` ([broker_apis.py:3490](../../backend/brokers/broker_apis.py#L3490)) memoizes a successful response for 5s; failures are never memoized.
Invariant: a failed or malformed NSE fetch never deletes existing closed-evening rows.
Open: a COM-listed date is treated as a full MCX holiday, so a morning trade on such a date is closed too; unverified whether the feed ever lists a morning "Open" on such a date.
Full incident history: CLAUDE_HISTORY.md.


**Expiry-day position freeze — snapshots persist until next market open (2026-09)** — Once a F&O
contract's own expiry passes, its final `daily_book` snapshot is served unchanged until 08:00 IST next
trading day; `daily_book` is the only data in the closed window, so frozen rows are never deleted early.
Classifier `expiry_status()` ([`backend/api/algo/expiry_freeze.py`](../../backend/api/algo/expiry_freeze.py)) returns
`not_expiry` / `frozen` / `refresh_eligible`. Closed-early positions use the 7-day orphan sweep unchanged.
Pipeline: the orphan sweep (`_delete_orphan_positions()`, `_delete_prior_orphan_positions()`) skips `frozen` rows;
`kind='positions_empty'` is written only on broker-confirmed zero (`_write_confirmed_empty_marker()`);
`_union_and_filter_expiry_frozen_rows()` stops a fresh batch masking frozen rows; `refresh_eligible` rows are excluded.
Derivatives: `derivativesMath.js:annotateOptionCandidates()` falls back to `decomposeSymbol()` for purged contracts
(sibling of `pageLoad.js:buildCandidatePositions()`). Live fetch: `is_live_row_past_freeze_window()`
([expiry_freeze.py](../../backend/api/algo/expiry_freeze.py)) is applied by `_filter_expired_live_rows()` in
`positions.py:_fetch()` before enrichment; `background.py:_preload_db_lkg_cache()` is hardened to match.
Invariant: both DB-snapshot and live-fetch paths now check expiry status; no path can leak an expired contract with stale pricing into live account totals.
Open: `expiry_if_closed_on_own_expiry_day()` still uses the last-Thursday MCX approximation; the live path reads the real expiry via `_mcx_future_real_expiry()`.
Full incident history: CLAUDE_HISTORY.md.


**MCX DST-aware non-agri close time — 23:30 while US DST is active, 23:55 in US winter; resolved, never hardcoded (2026-11-21; live on dev, prod pending)** — MCX non-agri commodity evening close (CRUDEOIL, NATURALGAS, GOLD, SILVER, COPPER, etc.) is 23:30 IST during US DST and 23:55 IST otherwise. `mcx_non_agri_close_time(date_)` ([derivatives.py](../../backend/api/algo/derivatives.py)) resolves it from the real US Eastern DST transition via `zoneinfo`; it replaces the old year-round flat `(23, 30)` hardcode.
- **Call sites.** `options.py` (`/analytics`, `/strategy-analytics`, `/chain-snapshot`); `expiry.py` (`ExpiryEngine._compute_theta`, `_parse_segment_close_times` via `resolve_dst_aware_sessions`). Shared helper `close_time_for_exchange()` ([date_time_utils.py:265](../../backend/shared/helpers/date_time_utils.py#L265)) is used by [derivatives.py:1087](../../backend/api/algo/derivatives.py#L1087), [agent_engine.py:616](../../backend/api/algo/agent_engine.py#L616), [grammar.py:489](../../backend/api/algo/grammar.py#L489), [actions_paper.py:93](../../backend/api/algo/actions_paper.py#L93), [metric_days_until_expiry.py:18](../../backend/api/algo/grammar_tokens/metric_days_until_expiry.py#L18) and [scope_positions_expiring_today.py:36](../../backend/api/algo/grammar_tokens/scope_positions_expiring_today.py#L36). `order_hold_gate._CLOSE_HM` removed ([order_hold_gate.py:185](../../backend/api/algo/order_hold_gate.py#L185)).
- **Order-placement gate.** `resolve_dst_aware_sessions(seg_cfg, today)` ([date_time_utils.py](../../backend/shared/helpers/date_time_utils.py)) swaps the commodity segment's evening-close entry for the resolved value and leaves other segments untouched. Used by `_segment_is_open()` and `_ae_segment_flags()` (`agent_engine.py`). Fails safe to the raw static list on resolver error. `closed_hours_or_broker()` needed no change; it reads the DB row through `exchange_clock.is_any_segment_open()`.
- **DB calendar and ticker stop.** The `exchange_schedule` MCX row (`gate='MCX', date IS NULL, session_name='regular'`) is read by `resolve_mcx_gate_bounds()` ([calendar_gate.py](../../backend/brokers/service/calendar_gate.py)), `exchange_clock._effective_gate_rows("MCX")` ([exchange_clock.py](../../backend/api/helpers/exchange_clock.py)) and `_ds_tick_mcx_stop()` (`backend/api/background.py`). Self-maintaining daily sync `_sync_mcx_dst_close_time_coro()` ([broker_apis.py](../../backend/brokers/broker_apis.py)) UPDATEs only `source='system'` rows, wired into the `if exch == "MCX":` block of `_task_holiday_refresh()` (`backend/api/background.py`), inside its own try/except.
- **Midnight-wrap fixes (`exchange_clock.py`).** The winter close-snapshot trigger (`close_time + 15 min`) wrapped to 00:10, and the weekday filter then checked the wrong session day. Fixed with additive primitives `_row_matches_date`, `_effective_gate_rows_for_date`, `_effective_snapshot_day_offset` and `_anchor_snapshot_datetime`; `sessions_with_snapshot_time_now()` and `is_market_active_for_prev_close()` check today's and yesterday's session. Also fixed: `_sg_recover_mcx_snapshot()` (takes full `now: datetime`, with an explicit upper bound `[anchor_dt, datetime.combine(today + 1 day, time(2,0)))`) and `_run_nav_compute_once()` (`target` clamped to `dtime(23, 59)` on a midnight-wrapping day). `_ds_tick_mcx_stop()` and `_sg_recover_mcx_close()` (close + 1 min) are unaffected.
- **Ticker window.** `_ticker_window_end(today)` (`background.py`) prefers the DB close time, then `mcx_non_agri_close_time(today)`, then the DST rule (`mcx_dst_rule_close_time`). No bare 23:30 fallback remains (2026-12-24). Used by `get_ticker_calendar_status()`, `_ds_tick_ticker_restart()`, `_sg_recover_ticker_connect()`, and the `_snapshot_stop_ticker()` reason text (display only).
- **Other fixes.** `GET /api/options/chain-snapshot` never passed `close_time=` for MCX underlyings (wrong by 8+ h every day); now resolved. `expiry.py` `_compute_theta` and `_parse_segment_close_times()` (now routes through `resolve_dst_aware_sessions`, with a `today` param). `market_lifecycle.py:_enumerate_exchanges(today)` now routes through `resolve_dst_aware_sessions()` (amended 2026-11-26, commit `28034b4e`), after a winter night fired `mcx:close` 24 min early.
- **Frontend.** `resolveExpiryCloseDateTime(expiryIso, isMcx)` ([mcxCloseTime.js:163](../../frontend/src/lib/data/mcxCloseTime.js#L163)), called from [OptionChainTab.svelte:328](../../frontend/src/lib/order/OptionChainTab.svelte#L328). The flat `MCX_CLOSE_MIN` constant is removed; [mcxCloseTime.test.js](../../frontend/src/lib/__tests__/data/mcxCloseTime.test.js) pins its absence.
- **Open residuals.** (1) Resolved 2026-12-24: `calendar_gate.py` no longer has a flat
  `_MCX_GATE_DEFAULT_CLOSE`; its fallback is `mcx_gate_default_close()`, the DST rule. (The former second item, `_session_guard()` reading today's rows after midnight, is gone with it: #139.)
- **Deploy state.** The code and the `exchange_schedule` sync are confirmed live on dev (`close_time 23:55`). Prod is pending the operator's explicit "deploy". The Invariant below says "confirmed live on both dev and prod", which predates this prod-pending state. It is kept verbatim and flagged here.
- **Single clock (2026-12-24, #25 OBS-01; commit `0f9eb5087`).** Every MCX evening-close read goes
  through `mcx_close_time(d)` ([mcx_hours.py](../../backend/shared/helpers/mcx_hours.py)). Order:
  the `exchange_schedule` MCX row that governs the date (an operator edit or special-session
  override wins), then `mcx_non_agri_close_time()`, then the DST rule `mcx_dst_rule_close_time()`
  (23:30 in US daylight saving, 23:55 otherwise). A bare 23:30 is never used as a fallback.
  Consumers: the visitor report (`mcx_report_clock`, auto = close + 5 min: 23:35 in DST, 00:00 in
  winter), broker-issue aggregation (`next_mcx_close_fire`, close + 15 min), the calendar gate
  fallback, and the default window end in `utils.get_nearest_time`.
  Tests: `test_mcx_close_single_clock_2026_12_24.py`.
- Tests: `test_mcx_non_agri_close_time.py`, `test_options_mcx_dst_close_time_wiring.py`, `test_mcx_dst_close_time_sync.py`, `test_exchange_clock_mcx_winter_snapshot_gap.py`, `test_session_guard_mcx_winter_snapshot.py`, `test_nav_compute_trigger_time.py::TestWinterWrapBugConfirmedNotFixed`, `test_chain_snapshot_mcx_close_time.py`, `test_order_gate_mcx_dst_aware.py`, `test_expiry_mcx_dst_residual.py`, `test_ticker_window_mcx_dst_aware.py`, `test_market_lifecycle.py`, `test_market_cycle_tokens.py`. Pre-existing suites kept green: `test_exchange_clock.py`, `test_exchange_clock_market_day.py`, `test_exchange_schedule.py`, `test_holiday_snapshot_cutoff.py`, `test_session_guard.py`, `test_background_triggers.py`, `test_background_helpers.py`, `backend/tests/broker/test_prev_close_fix.py`.
- Full incident history and per-fix detail: CLAUDE_HISTORY.md.
- Invariant: within `options.py`'s `/analytics`, `/strategy-analytics` and `/chain-snapshot`, within
  the `exchange_schedule` DB row (now self-maintaining and confirmed live on both dev and prod),
  within the YAML-driven order-placement gate (`_segment_is_open()`/`_ae_segment_flags()`, via
  `resolve_dst_aware_sessions()`), within `expiry.py`'s `_compute_theta()` and
  `_parse_segment_close_times()`, and within `background.py`'s ticker connectivity window
  (`_ticker_window_end()`, feeding `get_ticker_calendar_status()`, the market cycle's
  `ticker_connect` task, plus the display-only `_snapshot_stop_ticker()` reason string),
  MCX's non-agri close time is resolved from the real US DST calendar — never a flat hardcoded
  value. A cross-midnight snapshot/settlement trigger inside `exchange_clock.py`,
  `_sg_recover_mcx_snapshot`, and `_run_nav_compute_once` is always resolved against its OWN
  trading session's calendar date (or same-day-clamped, for NAV), via an absolute datetime
  comparison — never a bare time-of-day compared against "now"'s real-clock weekday. This
  invariant does NOT yet hold codebase-wide outside those surfaces — see the residual bullets above
  for every other site still on the old flat value.

- **Amended 2026-11-26 — `market_lifecycle.py` read the raw YAML session list.** `market_lifecycle.py:_enumerate_exchanges(today=None)` now routes through `resolve_dst_aware_sessions()` (commit `28034b4e`); before, a winter-night `mcx:close` fired 24 min early and nulled the EOD batch. Tests: `test_enumerate_exchanges_mcx_close_is_dst_aware_winter`, `test_enumerate_exchanges_mcx_close_is_dst_aware_summer`, `test_enumerate_exchanges_defaults_today_to_now_ist`, `test_exchange_is_open_mcx_stays_open_past_old_static_close_in_winter`. Full history: CLAUDE_HISTORY.md.
- Invariant: every reader of `market_segments` that decides MCX's close time — including a transition/event-dispatch module, not only a pure "is it open" gate — must resolve through `resolve_dst_aware_sessions()`. A module that re-derives its own copy of `hours_end` from the YAML segment dict, even once, can silently drift from the DST-resolved value the rest of the system now uses.


**Market-hour literals — one source, shrink-only ratchet (2026-12-24, #25 OBS-01).**
Commit `62bcca875`. Market-hour times in backend code come from the `exchange_schedule` rows (`exchange_clock`) or
`mcx_close_time()`. The only bare constants are the documented last-resort fallbacks and the fixed
non-schedule boundaries in [market_times.py](../../backend/shared/helpers/market_times.py).
[test_market_hour_literals.py](../../backend/tests/test_market_hour_literals.py) fails on any new
`time(H, M)` or "HH:MM" literal in `backend/` outside `market_times.py` and `exchange_clock.py`.
Its per-file allow-list (`market_hour_literals_allowlist.json`) may only shrink. The frontend and
`scripts/` are not covered by it.

**Pre-open LTP pinning — last_price = prev_close until each row's own segment opens (2026-10-22, commit `0538f0a7`).** Broker connectivity (08:00–23:31 IST) is wider than segment trading, so pre-open LTP could move a row before its local book opened. Real open times: NSE 09:15, MCX 09:00 ([backend_config.yaml](../../backend/config/backend_config.yaml); MCX/TRD/068/2026). The pin:
- **Predicate and prewarm.** `is_segment_pending_open(exchange, now)` ([snapshot_gate.py](../../backend/api/helpers/snapshot_gate.py)) is fail-open. `prewarm_pending_open_segments()` awaits the special-sessions cache first.
- **Pin.** Positions: `_resolve_pending_open_exchanges` and `_pin_pending_open_rows` ([positions.py](../../backend/api/routes/positions.py)), running after `apply_day_change_backstop`. Holdings: `_pin_pending_open_holdings` ([holdings.py](../../backend/api/routes/holdings.py)). Call sites: the perf poller in [background.py](../../backend/api/background.py) and the live-session NAV fallback in [auth.py](../../backend/api/routes/auth.py). Upstream prev_close comes from `daily_book.ltp` (`_override_stale_close_from_snapshot`, `_override_stale_close_for_holdings`).
- **Pinned values.** `last_price = prev_close`; `unrealised = (prev_close − avg_price) × qty`; `pnl = realised + unrealised`; day change fields `= 0`; `price_source = 'pending_open'`. `nav.js:baseDayPnlForPosition` needs no change.
- **Shared config.** `market_segments.commodity` open moved and was restored on 2026-10-22 (09:00 final). `_get_segments()` ([background.py](../../backend/api/background.py)) reads DB hours when the `exchange_clock` cache is warm. The frontend duplicate `MCX_OPEN_MIN` in [marketHours.js](../../frontend/src/lib/marketHours.js) must change in lockstep with the YAML.
- **Window (2026-12-24, #25 OBS-01; commit `8e4025584`).** `is_segment_pending_open()` is true only
  from the 08:00 session reset (`market_times.SESSION_RESET`) up to the segment's own open. Midnight
  to 08:00 is not pre-open, so the closed-hours LTP after the 23:55 MCX close is not pinned to
  prev_close. Before the fix the post-midnight window was pinned too: 24 of 24 MCX rows showed
  LTP = previous close and Day P&L 0 (prod, 00:10). Tests: `test_pending_open_after_midnight.py`.
- **Invariant:** last_price never diverges from prev_close until the row's own exchange segment has genuinely opened. The 08:00 system window is NOT the trigger. Full history: CLAUDE_HISTORY.md.

**Market-cycle event tokens — agents can trigger on a segment's open/close state (2026-10-22).** The per-segment flags reach grammar resolvers via `context["segment_flags"]` ([agent_engine.py](../../backend/api/algo/agent_engine.py#L3464)), `Context.segment_flags` ([agent_engine.py](../../backend/api/algo/agent_engine.py#L3002), [agent_evaluator.py](../../backend/api/algo/agent_evaluator.py#L248)) and the dry-run path ([routes/agents.py](../../backend/api/routes/agents.py#L537)). Tokens are defined in [agent_grammar.yaml](../../backend/config/grammars/agent_grammar.yaml#L369) and resolved in [grammar.py](../../backend/api/algo/grammar.py#L573).

| Token | Value |
|---|---|
| `is_mcx_open`, `is_nse_open` | 1.0 while the segment's session is open, else 0.0 |
| `minutes_since_{mcx,nse}_open` | Minutes since today's open; `None` while closed |
| `minutes_until_{mcx,nse}_close` | Minutes to today's close; `None` while closed |
| `minutes_until_{mcx,nse}_open` | `0` once open; `None` after today's close |
| `is_past_holiday_refresh` | 1.0 after `holiday_refresh_time` (default 05:30 IST), else 0.0 |
| `is_past_window_open` | 1.0 after today's 08:00 IST boundary, else 0.0 |

- `is_past_window_open` uses `session_date_of(now) == now.date()` ([expiry_freeze.py](../../backend/api/algo/expiry_freeze.py)), so 00:00–07:59 counts as the prior session. Known mismatch: the YAML description says "0.0 during the closed overnight window", but 23:31–23:59 reads 1.0. The code is right; the description needs correcting.
- `None`, never a coerced 0, when not applicable; the resolvers gate on the open flag. The 17:00 evening-holiday anchor ([agent_engine.py](../../backend/api/algo/agent_engine.py#L2464)) no longer requires `is_open`. `is_past_holiday_refresh` tests the clock only.
- Existing agents: `market-preclose-mcx` was retired 2026-10-28, replaced by `market-preclose-mcx-v2` (`minutes_until_mcx_close <= 30`). Tests: [test_market_cycle_tokens.py](../../backend/tests/test_market_cycle_tokens.py), 32 tests. Full history: CLAUDE_HISTORY.md.
- **Invariant:** a state-change trigger must treat a missing flag as unknown, never as closed or zero. An empty `segment_flags` (event-feed or hand-built `Context`) yields `None` for every token.



**CDS/BCD currency derivatives get their own order-hours group, 09:00-17:00 IST (2026-12-16)** —
- **Registry.** `ExchangeSpec.hours_group` ([exchanges.py](../../backend/shared/exchanges.py)): CDS and BCD are `"currency"`, everything else defaults to its `segment`. `CURRENCY_HOURS_EXCHANGES` and `hours_group_for_exchange()` read it; `exchanges.json` gains `currency_hours_exchanges` (`["CDS","BCD"]`). `segment` stays `"equity"`, so the margin wallet (`_preflight_margin_segment`), P&L bucket, pre-open pin and `market_segments` are unchanged.
- **Config.** New top-level `currency_hours` in `backend_config.yaml` (09:00-17:00, holidays via NSE, weekends closed). It is deliberately not inside `market_segments`, which `_build_context` maps by name to `nse`/`mcx` prefixes.
- **Gate.** `_build_context` adds `cds_open`/`cds_closed`/`minutes_*_cds_*` through `_ae_segment_flags(..., prefix="cds")`. `_symbol_exchange_open` reads `cds_open` for currency-group exchanges and falls back to `nse_open` when the key is absent (hand-built contexts), never to a quiet False.
- **`GET /api/market/status`** gains `cds_open: bool` (default False in the struct; falls back to `nse_open` when `currency_hours` is missing). `any_open` now includes it.
- **CDS/BCD pin (2026-12-24, GAP-66).** `is_segment_pending_open()` resolves CDS/BCD through `currency_hours` (09:00) via `segment_cfg_for_exchange()` ([segment_cfg.py](../../backend/api/helpers/segment_cfg.py)); equity stays 09:15.
- **Not changed.** `exchange_clock`/`exchange_schedule` (snapshots, ticker window), the `market_lifecycle` synthesized `cds` entry and the quote closed-hours batch gate still treat CDS as 09:15-15:30. Open follow-up.
- Invariant: which exchanges follow the currency session is decided only by `exchanges.py`; the hours gate never moves a margin wallet.
  Tests: `backend/tests/test_order_ticket_backend_fixes_2026_12_16.py`.

**Estimate flag `price_estimated` (2026-12-24, GAP-31/18/30)** —
- Additive bool on `PositionRow`/`HoldingRow` (default False): the displayed price is a best estimate or proxy, never a confirmed exchange price. The frontend renders a `*` suffix (same convention as the currency selector's missing-rate `*`). Distinct from `price_source == "pending_open"`.
- **NSE pre-open (GAP-31).** 09:00 until the equity segment opens, on a trading day: a live `last_price` differing from `prev_close` is kept and flagged (`positions_pending_open.is_segment_preopen_estimate_window`, `positions_pending_open._preopen_estimate_mask`); otherwise the pending-open pin is unchanged (MCX 08:00-09:00, holidays, no live ltp). `prev_close` is never touched.
- Invariant: an estimate is always flagged, and a flag never changes `prev_close` or the close_price/ltp invariant. Tests: `backend/tests/test_price_estimated_gap31.py`.
- **Closed-hours (GAP-18).** `price_source == "snapshot_unsettled"` rows (no stored settled close, broker last value shown) set `price_estimated=True`. Settled rows are not flagged although the stored close is itself a +15 min last-price proxy (no exchange close is fetched). Tests: `backend/tests/test_price_estimated_gap18.py`.
- **Expiry freeze (GAP-30).** A closed-hours snapshot row served under `expiry_freeze` status `frozen` (last snapshot, no exchange final settlement fetched) sets `price_estimated=True`. Tests: `backend/tests/test_price_estimated_gap30.py`.
- **SSOT and standing rule (operator 2026-12-24).** Wherever a value cannot be found, use the best estimate or proxy and flag it; never show an estimate as confirmed. The single field is `price_estimated` (constant `PRICE_ESTIMATED_FIELD`), set only through [price_estimate.py](../../backend/api/helpers/price_estimate.py): `mark_estimated_frame(raw, mask)` for DataFrames, `mark_estimated_row(row)` for msgspec rows. New producers add the field to their row struct (default False) and call these helpers; do not add a second name. The frontend renders `*` when it is True.


## Hard rules (summary, moved from CLAUDE.md 2026-12-26)

Read these before touching this area; the sections below hold the full mechanism and tests.

- *Market cycle is country qualified*: the engine takes now, day boundaries and stage times from the cycle's time zone and calendar, never from IST literals or exchange names; every `market_cycle_runs` read and write is scoped to the cycle code. IN only. See [market-cycle-framework.md](../features/market-cycle-framework.md) section N.
- *Market cycle reset needs `confirm=true`* for `send`, `never_repeat` and `five_tries` tasks (#162): a second run repeats a message or a broker console login. A new task with such a side effect declares one of those catchups or is added to `_CONFIRM_RESET`.
- *Closed-hours route gate*: `broker_fn` NEVER called when closed. Returns source tags: `'live'` / `'snapshot'` / `'snapshot-fallback'`. Every new data route MUST use. Tests patch `_any_segment_open()`.
- *Firm NAV (`/api/auth/firm-nav`, PUBLIC unauthenticated) has*: no leg of the public firm-NAV call chain may call the live broker while every segment is closed and a real snapshot exists; a broker call there is reached only as a genuine last resort, …
- *Snapshot freshness checker*: a freshness check must never classify a config-parse or DSN-construction defect as the expected "DB unreachable" exit.
- *Market daily window*: a late 08:00 catch-up must never overwrite that day's EOD `ltp`; `_pcf_eod_already_fired_today(today)` enforces this, with a DB-existence fallback on `kind IN ('holdings','positions')`.
- *`close_settled` double-fire on midnight rollover*: settlement is re-armed only by the open and close transitions, never by a calendar-date rollover. Downstream: `positions.py:_positions_snapshot`'s closed-hours qty=0 keep-filter uses a …
- *Market open/close determination*: every async caller awaits the special-sessions prewarm before the sync open check, and the caches key on `timestamp_indian()`, never `date.today()`.
- *MCX evening-closed holidays*: a failed or malformed NSE fetch never deletes existing closed-evening rows. Open: a COM-listed date is treated as a full MCX holiday, so a morning trade on such a date is closed too; …
- *Expiry-day position freeze*: both DB-snapshot and live-fetch paths now check expiry status; no path can leak an expired contract with stale pricing into live account totals. Open: `expiry_if_closed_on_own_expiry_day()` …
- *MCX DST-aware non-agri close time*: within `options.py`'s `/analytics`, `/strategy-analytics` and `/chain-snapshot`, within the `exchange_schedule` DB row (now self-maintaining and confirmed live on both dev and prod), within …
- *MCX DST-aware non-agri close time*: every reader of `market_segments` that decides MCX's close time — including a transition/event-dispatch module, not only a pure "is it open" gate — must resolve through …
- *Pre-open LTP pinning*: ** last_price never diverges from prev_close until the row's own exchange segment has genuinely opened. The 08:00 system window is NOT the trigger.
- *Market-cycle event tokens*: ** a state-change trigger must treat a missing flag as unknown, never as closed or zero. An empty `segment_flags` (event-feed or hand-built `Context`) yields `None` for every token.

## Calendar sprint (#25 Sprint 3, 2026-12-24)

- **Feed holidays reach the schedule calendar (GAP-14).** `exchange_clock_holidays` keeps `market_holidays` dates (NSE) in memory, reloaded with the schedule cache, and `_effective_gate_rows_for_date` returns a synthetic closed row (`open_time=None`) for the NON-MCX gate on those dates unless a real date-override row exists (Muhurat wins). MCX is excluded on purpose: it trades an evening session on NSE holidays and its closed days arrive as special-session rows.
- **Holiday refresh (GAP-27, GAP-36).** The 05:30 refresh mirrors `got | prev` into Tier 1, so manual `market_holidays` rows survive; `POST /api/admin/persistence/invalidate?store=holidays_snapshot` also clears Tier 2 (`holidays_store.drop_tier2`). A give-up after 08:00 no longer stamps the done-marker (`refresh_complete`), so a restart catch-up retries.
- **Special sessions (GAP-26).** `_SPECIAL_SESSION_CACHE` and `_MARKET_STATUS_CACHE` expire after 5 minutes (`special_session_ttl.TTL_S`); `invalidate?store=special_sessions` clears both. A sync read that cannot query returns the expired entry rather than `[]`. conn_service keeps its own cache and still needs its own refresh.
- **Gate name vs exchange (GAP-67).** `_get_segments()` reports `holiday_exchange="NSE"` for the NON-MCX gate (never the gate name).
- **Currency and gate-less exchanges (GAP-17, GAP-29).** `lifecycle` `cds` follows `currency_hours` (close 17:00, settle 17:15); `is_exchange_open` answers CDS/BCD from `currency_hours` and BCD/NCO (in no gate) from their own segment config instead of fail-open True. No `exchange_schedule` rows or migration were added. Open: direct-ticker mode still unsubscribes CDS/BCD at 15:31 with the NON-MCX gate (no-op under conn-service).
- **Startup snapshot (GAP-73).** Skipped (after one reload attempt) while the schedule cache is cold.
- **GAP-52, GAP-54, GAP-77.** The post-midnight MCX ticker stop reads the previous session's rows; the `is_any_segment_open` docstring now says a YAML edit needs an API and conn_service restart; the weekend 08:00 tick makes no broker call since GAP-02 (pinned by test).
- Tests: `test_calendar_holiday_overlay`, `test_holiday_refresh_gap27_36`, `test_special_session_ttl`, `test_cds_lifecycle_hours`, `test_ungated_exchange_open`, `test_startup_snapshot_cold_schedule`, `test_calendar_misc` (all `_2026_12_24`).

**Calendar follow-up (2026-12-24, operator picks).** Full-day MCX holidays (COM `morning_session` and `evening_session` both Closed) are kept under `market_holidays` key `MCX_FULL` ([mcx_full_holidays.py](../../backend/api/helpers/mcx_full_holidays.py)) and close the MCX gate all day; an NSE-only holiday leaves the MCX evening session untouched. This is separate from the legacy rule above (every evening-closed COM date is a zero-width special session, closed all day for `is_market_open`), which is unchanged. `seed_and_warm` also seeds a `CURRENCY` gate row (CDS, BCD; hours from `currency_hours`; NSE holiday overlay; snapshot owned by the `cds` lifecycle events) and adds NCO to the `source='system'` MCX default row ([exchange_schedule_gates.py](../../backend/api/helpers/exchange_schedule_gates.py)); an existing row is never overwritten. Weekend/holiday `nav_daily` rows carry a `[non-trading day: carry-forward ...]` note tag ([nav_note_tags.py](../../backend/api/algo/nav_note_tags.py)). Tests: `test_mcx_full_day_holiday`, `test_exchange_schedule_gates`, `test_nav_non_trading_tag` (`_2026_12_24`).

## Sprint 6b (#25, 2026-12-24)

- **One accessor per market-hour default** (`backend/shared/helpers/market_times.py`): `segment_hours()` / `segment_hours_str()` for a YAML segment window, `holiday_refresh_time()`, `nse_close_on(date)` (schedule row for that date, else 15:30), `EXPIRY_CHECK_DEFAULT`, `CLAUDE_WAIT_DEFAULT`, `POST_MIDNIGHT_GUARD` (the `0200-all-maint` stage time). The literal ratchet allow-list shrank accordingly. A new "09:15"/"15:30" `.get(...)` fallback anywhere else fails `test_hardcoded_hours_consolidation_2026_12_24.py`.
- **`sessions` on `/api/market/status`** (additive): today's window per segment, special sessions included. `frontend/src/lib/data/marketSessions.js` holds the only frontend literal hours (cold-start `FALLBACK`); `marketHours.js` uses the server window once a status for the current IST date has landed. The status booleans stay authoritative while fresh; the window matters when the status is stale (clock fallback), for session-boundary refetches and the book grace window.
- **Monitoring (no scheduler):** `snapshot_health` on `close_settled` (an account with no snapshot rows at all, prev_close ~ ltp), `mcx_schedule_assert` after the daily DST sync, `special_session_reminder` (Muhurat) in the same daily refresh. All three emit through `helpers/calendar_alert.py` (CRITICAL, alert-tagged, accounts masked; no routing rows added, so they reach the catch-all).
- **DB:** `database_migrations_unique.py` adds a missing unique index only when no duplicate rows exist (CRITICAL log otherwise).
- **Holiday feed key:** `holiday_feed_key()` maps gate names (`NON-MCX`) to `NSE` before any holiday read or write.

## Known gap: ad-hoc same-day exchange closure (#109, 2026-12-26)

The holiday refresh is one 05:30 job (retried every 30 min until 08:00). An exchange that closes unannounced after that (circuit halt for the day, outage) is only represented through manual `market_special_sessions` rows. There is no safe automatic signal today: an absent broker tick or an empty quote is also what a thin instrument or a broker outage looks like, and acting on it would flip open/closed for every consumer. Operator procedure: add a `market_special_sessions` row for the date (highest precedence). Candidate future signal (not built): N consecutive fresh ticks stale on index tokens of both brokers during an open window raises an operator alert (never changes the gate).

## Post-close checks (#109)

On every settled close: `snapshot_health` (account with no rows at all, prev_close ~ ltp), `daily_snapshot_alerts.alert_settlement_ltp_gaps` (held rows on a closed exchange with NULL/zero settlement ltp; read-only), and per snapshot `alert_zero_row_snapshot` (positions held at the broker but zero rows written). Each alerts once per session date with masked accounts; none touches the close_price/ltp invariant or the prev_close roll.

NAV timing: the 16:00 `_task_nav_compute` is legacy and never started; the NAV row is written by `_run_nav_compute_once` in the market cycle's `nav_final` task (every heartbeat) at the MCX settle moment (about 23:45 winter 00:10), falling back to the NSE settle (about 15:45) on an MCX holiday, plus the interim write of the `nav_interim` task at NSE close (`_snapshot_nav`).

## Staleness windows (#100, #86)

Each consumer keeps its own window; they are not copies of one value. Do not merge two of them without deciding what each surface should then show.

| Window | Value | Where | What it decides |
|---|---|---|---|
| Quote served from cache first | 3 s (setting `quote.cached_first_s`; 0 for strict reads) | `api/helpers/quote_gateway.py` | How old a cached quote may be and be served without a new broker call |
| Quote fallback | 10 s (setting `quote.stale_max_s`) | `api/helpers/quote_gateway.py` | How old a good quote may be and still be served after a failed or slow fetch |
| Quote label on the ticket | 10 s (`QUOTE_STALE_AFTER_MS`) | `frontend/src/lib/order/quoteGuard.js` | When the depth panel says the quote is old. A literal: the screen does not read the setting |
| Ticker status | 60 s | `brokers/kite_ticker.py`, `brokers/mmap_ticker.py` `status()` | Which subscribed symbols are listed as stale in health views |
| Late fill | 60 s (`DELAYED_AFTER_S`) | `api/algo/trade_fill_context.py` | Fill row marked `delayed` |
| Screen tick feed | 75 s (`TICK_STALE_MS`, `STALE_THRESHOLD_MS`) | `frontend/src/lib/data/tickStaleness.svelte.js`, `symbolStoreArbitration.js` | "TICKS STALE" badge, and when a stored live price may be replaced. The two are pinned equal by `symbolStoreMergeWiring.test.js` |
| Fill context cache | 120 s | `api/algo/trade_fill_context.py` | Cached tick or positions frame too old to record against a fill |
| Entry baseline guard | 180 s | `api/algo/entry_baseline.py` | Age of a fill beyond which the underlying spot is no longer fetched for it |
| Market probe | 15 min | `shared/helpers/market_probe.py` | Last trade older than this means the exchange is not trading |
| P&L sync | 3 days | `api/background_tasks/pnl_sync.py` | Broker history sync reported as overdue |
| Stored LTP field | 7 days (`LTP_FIELD_STALE_MS`) | `frontend/src/lib/data/symbolStoreArbitration.js` | Bound on how long an unrefreshed last price survives in the screen store |
| FX rate table | fresh 24 h, usable 7 days | `shared/helpers/fx_rates.py` | After 24 h a new table is fetched; an older one is served flagged stale up to 7 days |
| Saved funds file | 4 days (`MAX_AGE_DAYS`) | `api/helpers/funds_persist.py` | Older file is not loaded at start |
| Macro figures in the market digest | 180 days | `shared/helpers/market_digest.py` | Older figure is left out |

Backend paths are under `backend/`.
