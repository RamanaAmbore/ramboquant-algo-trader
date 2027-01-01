# Common tasks — where to make changes

Moved verbatim from CLAUDE.md on 2026-12-15.

> Since v3.0.0 several files named below (`chase.py`, `agent_engine.py`, `event_agents.py`, `models.py`, `positions.py`, `options.py`, `broker_apis.py`, `sim/driver.py`) are facades over sibling modules (`chase_*`, `agent_engine_*`, `event_agent_specs`, `models_*`, `positions_*`, `options_*`, `broker_{calendar,enrich,last_good}`, `sim/sim_*`). If a symbol is not in the named file, `grep -rn "def <name>" backend/`; the layout table is in `docs/DESIGN_GUIDE.md` section 4.5.2a.

## Common Tasks — Where to Make Changes

| Task | Files |
|---|---|
| Add new page | SvelteKit route + nav entry in `+layout.svelte` |
| Change page content | `backend/config/frontend_config.yaml` |
| Change Gemini prompt | `backend/config/frontend_config.yaml` |
| Change retry behaviour | `backend/config/backend_config.yaml` |
| Change log verbosity | `backend/config/backend_config.yaml` |
| Add broker account | `backend/config/secrets.yaml` |
| Change deploy routing | `webhook/dispatch.sh` |
| Add an exchange, or change an exchange's segment / F&O / commodity classification | `backend/shared/exchanges.py` (`_REGISTRY` row), then `python scripts/generate_exchange_artifacts.py` (regenerates `frontend/src/lib/generated/exchanges.json` and the 3 exchange enums in `agent_grammar.yaml`); `backend/tests/test_exchange_artifacts_drift.py` and `test_exchanges_registry.py` must pass |
| Change Kite Console sync timeouts, fresh-page-per-group, or the staggered CSV wait | `scripts/kite_console_pnl_sync.py`: `refresh_page()` (~L480), `navigate_to_reports()` nav-timeout vs 5xx classification (~L750), `_CSV_EXPORT_STALENESS_WAIT_BASE_S` / `_CAP_S` (~L2632), `applies_staggered_wait` gate in `trigger_download()` (~L1133) |
| Change the Kite Console sync's same-day retry count/interval or the daily P&L chain | `FIVE_TRIES` in `backend/api/algo/market_cycle_types.py`; tasks in `backend/api/algo/market_cycle_pnl.py`; step commands and timeouts in `backend/api/background_tasks/pnl_sync.py` |
| Change tab title / SEO | `frontend/src/app.html` + per-route `<svelte:head>` |
| Change footer | `backend/config/frontend_config.yaml` |
| Change loss threshold | `/agents` page → edit `loss-*` agent condition |
| Change `loss-positions-total` floor / rate gate / cooldown (pure F&O theoretical loss, 3 leaves) | `backend/api/algo/agent_engine.py` (`_LOSS_AGENTS` `loss-positions-total`, `_AE_CONTENT_MATCHED_COND_MIGRATIONS["loss-positions-total"]`, `_update_portfolio_theo_total_history`) + `backend/api/algo/grammar.py` (`_underlying_theo_legs_since_baseline_and_entry`, `_portfolio_theoretical_loss_since_entry`/`_daily`) + `backend/api/algo/grammar_tokens/metric_theoretical_{total,daily}_loss.py` + `metric_theo_total_rate_{abs,pct}.py` |
| Change `loss-positions-underlying-divergence` (portfolio-total divergence level, rate leaves, threshold, cooldown) | `backend/api/algo/agent_engine.py` (the BUILTIN_AGENTS entry at [:3495](../../backend/api/algo/agent_engine.py#L3495), `_update_portfolio_divergence_total_history` at [:1001](../../backend/api/algo/agent_engine.py#L1001), `_AE_CONTENT_MATCHED_COND_MIGRATIONS["loss-positions-underlying-divergence"]`, `_LOSS_POSITIONS_UNDERLYING_DIVERGENCE_PRE_TOTAL_COND`, `_ae_sync_divergence_cooldown` at [:5489](../../backend/api/algo/agent_engine.py#L5489)) + `backend/api/algo/grammar_tokens/metric_underlying_loss_divergence_total_signed.py` (shared walk `_underlying_divergence_by_underlying`) + `metric_divergence_total_rate_abs.py` / `metric_divergence_total_rate_pct.py` + `backend/api/algo/grammar.py` (`PORTFOLIO_DIVERGENCE_RATE_KEY`, [:931](../../backend/api/algo/grammar.py#L931)) |
| Grouped rich-alert body (co-firing leaves) | `backend/api/algo/agent_engine.py:_ae_group_alert_rows` + `backend/shared/helpers/alert_utils.py:_tg_rule_line` / `_tg_alert_body` / `_email_alert_body` |
| Change alert recipients | `backend/config/secrets.yaml` on server |
| Change news accumulate / dedup / display window / 2-year retention | `backend/api/routes/news.py` (`_title_fingerprint`, `_is_near_duplicate`, `_DEDUP_WINDOW_DAYS`, `_DISPLAY_WINDOW_DAYS`, `_perform_news_daily_refresh_once`, `_perform_news_retention_purge_once`) + `backend/api/background.py:_daily_content_refresh_cycle` |
| Change Market Outlook generation, prompt or schedule | `backend/shared/helpers/genai_api.py:get_market_outlook` + `backend/config/frontend_config.yaml` (`genai_outlook_system_msg` / `genai_outlook_user_msg`) + `backend/api/background.py` (`_perform_outlook_refresh_once`, `_attempt_outlook_refresh_if_ready`) |
| Deploy notification | `backend/config/backend_config.yaml` on server |
| Market hours | `backend/config/backend_config.yaml` |
| Summary timing | `backend/config/backend_config.yaml` |
| Order-entry grammar | `backend/config/grammars/orders.yaml` |
| Toggle agent default status | `backend/api/algo/agent_engine.py` |
| Expiry pre-close alert + auto-close (exchange-pure, one agent per exchange per role, 4 total) | `backend/api/algo/agent_engine.py` (`expiry-day-{mcx,nse}-preclose-alert`/`expiry-day-{mcx,nse}-itm-auto-close`, `_v2_expiry_preclose_alert_section`, `_v2_expiry_exchange_breakdown_or_empty`) + `backend/api/algo/actions_live.py:_action_live_expiry_auto_close` (unchanged — narrows via `params.exchange`) + `backend/api/algo/grammar_tokens/metric_is_expiry_preclose_{alert,close}_window.py` (`_metric_factory_is_expiry_preclose_window_for_exchange`, `_is_exchange_expiring_exactly_today`) |
| Expiry morning preview (two agents, one per exchange) | `backend/api/algo/agent_engine.py` (`expiry-day-mcx-morning-preview`/`expiry-day-nse-morning-preview`, `_v2_expiry_morning_preview`) + `backend/api/algo/grammar_tokens/metric_is_expiry_morning_preview_window.py` (`_metric_factory_is_expiry_morning_preview_window`) |
| Double-close-prevention guard for expiry closes | `backend/api/algo/order_inflight.py:position_busy` (#224, every agent close/place/release and `close_positions()`) |
| Expiry risk alerts (`expiry-nfo-risk-alert` and `expiry-mcx-risk-alert`, split into exchange-pure agents 2026-11-26; the 2026-11-19 merge is historical) — classifier and pre-close window suppression | `backend/api/algo/grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py` (`classify_from_context`) + `backend/api/algo/grammar_tokens/scope_positions_expiring_today_nfo.py` (`qty != 0` filter) + `backend/api/algo/agent_engine.py` (`_EXPIRY_RISK_AGENTS`, `_AE_CONTENT_MATCHED_COND_MIGRATIONS`) + `backend/api/algo/expiry.py` (`classify_prepared`) |
| Expiry close hold/release | `/admin/settings` → `expiry_close_hold_enabled` (inverted: `true`=held, default) |
| Close short option at 75% profit (`exit-tp-short-option`) | `backend/api/algo/agent_engine.py` (seed spec + `_v2_exit_tp_short_option_enrichment`) + `backend/api/algo/profit_hold.py` + `backend/api/algo/grammar_tokens/metric_short_option_gain_from_entry_pct.py` + `backend/api/algo/actions_live.py:_al_maybe_stage_agent_close_hold` |
| Generic agent-close hold/release/auto-release infra (`require_release`) | `backend/api/algo/actions.py:_dispatch_live_action` + `backend/api/algo/actions_live.py` (`_al_maybe_stage_agent_close_hold`, `_al_agent_close_recently_cancelled_this_session`) + `backend/api/background.py:_task_agent_close_auto_release` |
| Dhan/Groww margin enforce | `/admin/settings` → `preflight.enforce_margin_{dhan,groww}` |
| Execution mode reset to LIVE on admin/designated prod login | `backend/api/routes/execution.py:reset_to_live_mode` (called from `auth.py:login`) |
| Add MCP tool | `backend/mcp/kite_server.py` @app.tool() |
| Tune MCP audit | `/admin/settings` |
| Update macro data | `backend/config/backend_config.yaml` |
| Day P&L formula | `backend/api/algo/pnl_math.py` (`current_total_profit`, `baseline_diff_day_pnl`) + `frontend/src/lib/data/nav.js` (`baseDayPnlForPosition`, `currentTotalProfit`) |
| Day P&L rollup stores (positions) | `frontend/src/lib/data/portfolioStore.svelte.js` (account/symbol/total rollups); per-row `prev_settlement_pnl` backfilled in route-level responses |
| Lifetime P&L % column (Pulse Positions / derivatives Legs) | `frontend/src/lib/data/pulseColumns.js:_pnlPctValueGetter` (`pnl_pct`) + `frontend/src/lib/data/derivativesMath.js:legPnlPct` — both read the same `|avg × qty|` cost-basis formula, confirmed to agree deliberately |
| Capt % column (lifetime P&L as a % of theoretical Exp P&L) | `frontend/src/lib/data/pulseColumns.js:mkCaptPctCol` (Pulse Positions grid) + `frontend/src/lib/data/derivativesMath.js:legCaptPct` (derivatives Legs grid, wired via `CAND_COLUMN_SPECS`/`CandidateLegRow.svelte`) — null-guarded on near-zero/absent Exp P&L, never Infinity/NaN; Holdings and summary/TOTAL rows deliberately excluded (2026-11 scope decision, not a gap) |
| Baseline query (Day P&L snapshot path) | `backend/api/routes/positions.py:_SESSION_ANCHOR_CUTOFF_TS_SQL` + `_fetch_baseline_pnl_map` (derives 08:00 IST session boundary from `captured_at`, not `date` column; handles holdings-sold CNC split via `kind IN ('positions','holdings')`) |
| Market daily window / WebSocket lifecycle | `backend/api/background.py` + `backend/brokers/kite_ticker.py` |
| Market open/closed check | `backend/shared/helpers/date_time_utils.py:_segment_is_open` (YAML config) or `is_market_open` (gate-shaped dicts) |
| 05:35 IST market-status alert (Telegram always; ntfy only when a segment is open) | `backend/api/background.py:_ds_tick_market_status_report` (trigger) + `backend/api/algo/actions_live.py:_action_live_send_market_status` (handler, registered in `_NOOP_ACTION_HANDLERS` in `backend/api/algo/actions.py`) + `backend/config/grammars/agent_grammar.yaml` (`send_market_status` token) + `market-status-report` built-in in `backend/api/algo/agent_engine.py` |
| MCX evening-closed holiday handling | `backend/brokers/broker_apis.py:_fetch_mcx_evening_closed_dates` + `_upsert_mcx_evening_closed_sessions_coro` |
| Pulse Chg% / Day P&L % denominator | `frontend/src/lib/data/pulseUnified.js` (`_prevCloseSsot`, `finalizeRows`) |
| Derivatives Legs / Paired / Exp Close view (dropdown, default Legs grouping) | `frontend/src/routes/(algo)/admin/derivatives/+page.svelte` (`legsTab`) + `frontend/src/lib/data/candidateRowComposition.js:composeDisplayedCandidates` + `frontend/src/lib/data/pairGroupSort.js:sortRowsByAccountOnly` |
| Postback subscribe new instrument | `backend/api/routes/orders.py:_subscribe_filled_pairs()` — canonical helper resolves (symbol, exchange) to token and calls `subscribe_with_sym()` (NOT bare `subscribe()`, which silently drops ticks). Wired into: Kite/Dhan/Groww postbacks, admin reconcile sweep, open-order watchdog, chase terminal-fill detection |
| `cancel_all_orders` CLI statement | `frontend/src/lib/command/grammars/agents.js` (bare-statement compile kind) + `backend/api/routes/orders.py` (`POST /api/orders/cancel-all`) + `backend/api/algo/actions_live.py` (`cancel_all_orders_scoped` shared helper) |
| F&O order qty convention | `backend/api/routes/orders_place.py:_ticket_validate_input` + `frontend/src/lib/order/orderTicketSubmit.js` |
| NAV breakdown | `frontend/src/lib/data/nav.js` + `backend/api/algo/nav.py:compute_firm_nav` |
| Kite real-cash NAV formula (per-account `nav`, cash sign, options vs. futures M2M) | `backend/api/algo/nav.py` (`_resolve_broker_kind_for_account`, `_funds_kite_cash_from_df`, `_positions_kite_mtm_from_df`, `_kite_nonoption_term`, `_nav_account_row`) |
| LTP-override scaffold | `backend/api/helpers/ltp_patch.py` |
| Mask account in text | `backend/shared/helpers/utils.py:mask_account_in_text` |
| Mask account in log records (all handlers + `log_events`) | `backend/shared/helpers/log_store.py:_AccountMaskFilter` (wired in `ramboq_logger.py:get_logger`) |
| Account mask registry incl. numeric Dhan client_id | `backend/shared/helpers/utils.py:register_accounts(accounts, client_ids=)` |
| Snapshot freshness check config / DSN | `scripts/check_stale_snapshots.py` (`yaml.safe_load`, `_build_dsn` quoting) |
| Ticker idle state on non-trading days | `backend/api/background.py:_ticker_calendar_refresh_idle_status` + `frontend/src/lib/data/brokerHealthState.js:brokerAccountDisplayState` |
| Closed-hours broker-call gating (order-poll sweeps; the trail-stop/OCO tasks the label named were deleted in T3.2, bracket-removal) | `backend/api/background.py:is_any_segment_open_cached` (fails open) + `_resolve_market_status_today` (once-per-IST-day cache); call site `backend/api/algo/order_poll.py:_task_order_poll` |
| Ticker nightly WS stop/restart, conn_service (DB-calendar driven: MCX close+1 min / next open) | `backend/brokers/service/app.py:_task_daily_ticker_cycle` (+ `_restart_ticker_for_new_day`) + `backend/brokers/service/calendar_gate.py:resolve_mcx_gate_bounds` / `ticker_quiet_window_now` (reads `exchange_schedule`) + `backend/brokers/kite_ticker.py:TickerManager.disconnect_keep_reactor` |
| Postback fan-out | `backend/api/routes/orders.py:_postback_broadcast_fanout` |
| Ticket placement | `backend/api/routes/orders_place.py:ticket_order_handler` |
| Basket order | `backend/api/routes/orders_basket.py` |
| Percentage formatters | `frontend/src/lib/format.js` |
| Change FX rate source, cache TTLs or stale-fallback window (navbar currency) | `backend/shared/helpers/fx_rates.py` (`get_fx_rates`, `_TTL_FRESH`, `_TTL_STALE_MAX`, `_RETRY_AFTER_FAILURE`, `_DB_CACHE_KEY`) + `backend/api/routes/meta.py` (`GET /api/meta/fx-rates`) |
| Add a currency to the navbar currency selector | `frontend/src/lib/data/currencyMath.js` (`CURRENCY_REGIONS`: ISO-2 key → `{code, symbol}`; renamed from `COUNTRY_CURRENCY` 2026-12-14). The selector list is built from its keys via `_selectableCurrencyRegions()` in `(algo)/+layout.svelte`. Confirm the code exists in the fetched rate table. No backend change needed |
| Payoff what-if DTE slider (`as_of_days`) | `frontend/src/routes/(algo)/admin/derivatives/+page.svelte` (`_asOfDays`, `_onPayoffAsOfDaysChange`, `_saveCache` guard) + `frontend/src/lib/api.js` (`fetchStrategyAnalytics`) + `backend/api/routes/options.py` (`StrategyRequest.as_of_days`, `_strategy_apply_as_of_days_override`); see frontend-ui.md |
| Exchange precedence (MCX vs NCO etc.), cross-exchange tick demotion | `frontend/src/lib/data/exchangeSegment.js:exchangeRank` (the one rank) + `symbolStoreArbitration.js` (`_GUARD_CLASSES` from `exchanges.json` `demotion_classes`) + `instruments.js` (index) + `anchorQuoteKey.js` |
| Chain / ticket underlying header chip | `frontend/src/lib/data/resolveUnderlying.js:resolveScopedHeaderChip` (+ `mcxUnderlyingFutureForExpiry`) |
| Ticket exchange / symbol-picker handoff | `frontend/src/lib/order/OrderTicket.svelte` (`_effExchange`) + `frontend/src/lib/SymbolPanel.svelte` (`onSymbolChange(sym, exchange)`) |
| Closed-position lots/qty display | `frontend/src/lib/data/closedQty.js` (`closedContractsFor`, `closedLotsFor`) + `expiryPnl.js:splitClosedReopened` (stamps `_closedQty`) + `lotsForRow.js` |
| Performance page positions/summary TOTAL, row key, NAV grid empty rows | `frontend/src/lib/data/positionsTotals.js` (`positionsTotalsRow`, `summaryTotalFromBody`, `perfRowKey`, `navRowHasData`) + `PerformancePage.svelte` |
| NavStrip / NavBreakdown P-slot labels | `frontend/src/lib/data/pSlotLabels.js` (`PILL_LABELS`, `POPUP_LABELS`) |
| Country filter helpers (account/row in selected country) | `frontend/src/lib/data/countryMath.js` |
| Closed-hours funds live-call gate | `backend/api/helpers/snapshot_gate.py` (`funds_same_trading_session_as_now`, `fresh_live_call_allowed`) + `backend/api/routes/funds.py` + `backend/api/algo/nav.py:_fetch_funds_phase` |
| Commodity-exchange predicate, `daily_book` segment, shared Kite-account filter | `backend/shared/exchanges.py:is_commodity_exchange` + `backend/api/algo/daily_snapshot.py` + `backend/api/helpers/kite_accounts.py` |
| Migrate another money surface to the converted formatters | `frontend/src/lib/data/moneyFmt.js` (`moneyFmt`, `moneyCompact`, `moneyFmtGrid`) + a `currencyStore.version` `$effect` calling `refreshCells({force: true})` (pattern at `PerformancePage.svelte:242`). Backlog: the "Deferred" list in the 2026-12-09 CLAUDE.md navbar currency entry. Never convert Volume/OI or percentage columns |
| Chart self-heal threshold | `/admin/settings` |
| Backfill admin endpoint | `POST /api/admin/persistence/backfill` |
| Backfill CLI | `scripts/persistence_mode.py` + `scripts/backfill_ohlcv.py` |
| Perf dashboard | `frontend/src/routes/(algo)/admin/metrics/PerfRuntimeTab.svelte` (moved from `admin/perf/+page.svelte`; row corrected 2026-11, found stale during T3.5 doc cleanup, unrelated to Bracket) |
| Virtual root display | `backend/api/algo/symbol_resolver.py` + `frontend/src/lib/data/rootOf.js` |
| Underlying spot resolution | `frontend/src/lib/data/resolveUnderlying.js:resolveUnderlyingTradingsymbol` + `frontend/src/lib/data/underlyingSpotStore.svelte.js:getUnderlyingSpot` (derivatives Snapshot, NavStrip, and Pulse Exp P&L) |
| Real-anchor-contract display consistency (MCX bimonthly roots, held positions) | `frontend/src/lib/data/resolveUnderlying.js:resolveAnchorContractSpot`/`pickHeldAnchorContract`/`resolveDisplayUnderlyingTs` + `backend/api/schemas.py:PositionRow.underlying_anchor_contract` + `backend/api/routes/positions.py:_enrich_position_greeks`/`_subscribe_mcx_anchor_contracts_nowait` + `backend/api/background.py:_add_mcx_spot_anchors` |
| MCX lot-size overrides | `backend/api/routes/instruments.py` |
| Chart state (symbol, range, OHLCV) | `frontend/src/lib/data/chartStore.svelte.js` |
| Activity tab persistence | `frontend/src/lib/data/activityStore.svelte.js` |
| Order ticket prefill | `frontend/src/lib/stores.js` |
| Order reconcile / broker-truth check | `backend/api/routes/orders_helpers.py:get_broker_order_truth` / `apply_order_truth` (the accessor) + `backend/api/algo/order_poll.py` (`reconcile_row_and_followup`, `_task_order_poll`) |
| F&O entry-baseline capture (real underlying price at fill time) | `backend/api/algo/entry_baseline.py` (`schedule_entry_baseline_capture`, `_capture_one`, `fetch_entry_baseline_rows`) + `backend/api/routes/orders_postback.py:_pb_write_ledger_fills` (the one capture choke point, 4 call sites) + `backend/api/models.py:FoEntryBaseline` |
| Same-day model_price entry-baseline tier | `backend/api/routes/positions.py` (`_model_resolve_leg_baseline_inputs`, `_model_resolve_entry_map`, `_model_flatten_entry_rows`) |
| Payoff-clip order overlay / real entry-spot marker | `backend/api/algo/payoff_clip.py` (`_enrich_frames_with_order_overlay`, `_build_order_overlay_rows`, `TimelineFrame.order_overlay`/`.entry_spot`, `render_frame_curve`) |
| Update feature spec | `docs/specs/<NAME>_SPEC.md` |
| Update operator guide | `docs/guides/<NAME>_GUIDE.md` |
| Update architecture doc | `docs/DESIGN_GUIDE.md` → regenerate with `python3 docs/generate_pdf.py` |
| Add audit snapshot | `docs/audits/AUDIT_<TOPIC>.md` |
| Update ops runbook | `docs/deployment.md` |
| Chase Kill / CANCEL_FAILED retry | `backend/api/routes/orders.py:kill_chase` + `chase.py:mark_order_killed` |
| Kite Console P&L / tradebook / ledger backfill (Playwright, cooloff-isolated) | `scripts/kite_console_pnl_sync.py` (`--mode backfill\|sync`, `--segment`, `--ledger-only`) + `KiteConsolePnlSync` in `backend/api/models.py` |
| Dhan historical trade / ledger backfill (REST SDK, shared token) | `scripts/dhan_pnl_sync.py` + `backend/brokers/adapters/dhan.py` (`trade_history`, `ledger_entries_raw`, `funds_ledger`) |
| Historical order / trade / funds / Console P&L routes | `backend/api/routes/history.py` (`/api/admin/history/*`) + the seven `get_*_history` / `get_pnl_summary` MCP tools in `backend/mcp/kite_server.py` |
| P&L reconciliation disagreement alert | `backend/api/algo/event_agents.py:PNL_RECONCILIATION_AGENT` (`pnl-reconciliation-alert`) + `alert_routing.py:_PER_SLUG_OVERRIDES` |
| Auto-staged hedge leg (`hedge_pct`) | `backend/api/algo/hedge_strike.py` + `backend/api/algo/actions_live.py:_action_place_order` (hedge helpers) + `frontend/src/lib/order/OptionChainTab.svelte` (Hedge checkbox) + `docs/specs/AGENTS_GRAMMAR_EBNF.md` (spec) |
| Alert identity line + email subject ("Alert:" label) | `backend/shared/helpers/alert_utils.py:dispatch_payload` (merged `alert_line`) + `_email_alert_body` |
| MCX real per-contract expiry (live freeze filter) | `expiry_freeze.py:_mcx_future_real_expiry` |
| MCX option-to-future devolvement/pricing resolution (the one shared rule) | `backend/api/algo/derivatives.py:resolve_mcx_option_underlying_future` (pure core) + `_mcx_futures_by_root_index` (per-root cache) — consumed by `lookup_future_for_option`/`_resolve_monthly_option_future`, `option_underlying_quote_key`/`_mcx_nearest_future_symbol`, and `backend/api/algo/expiry.py:_mcx_devolvement_future_symbol`/`_future_matches_option_devolvement` |
| MCX DST-aware non-agri close time (23:30 in-DST / 23:55 winter) | `backend/api/algo/derivatives.py:mcx_non_agri_close_time`, used by `options.py` (`/analytics`, `/strategy-analytics`, `/chain-snapshot`) and `backend/api/algo/expiry.py` (`ExpiryEngine._compute_theta`, `_parse_segment_close_times` via `resolve_dst_aware_sessions`). Self-maintaining `exchange_schedule` DB sync wired: `broker_apis.py:_sync_mcx_dst_close_time_coro` in `background.py:_task_holiday_refresh` — confirmed live on dev (`close_time: 23:55:00` queried directly from `exchange_schedule`); prod still on `dev` only, pending the operator's "deploy" (see CLAUDE.md entry's "Live DB state" bullet). Order-placement gate: `date_time_utils.py:resolve_dst_aware_sessions`, used by `_segment_is_open()` and `agent_engine.py:_ae_segment_flags` — confirmed on dev via the real `_ticket_gate_market_hours_and_align_price()` at 23:40/23:56 IST on a genuine future trading day. Ticker connectivity window (idle badge, first-connect restart tick, SessionGuard cold-start catch-up, stop-ticker reason text): `backend/api/background.py:_ticker_window_end`, used by `get_ticker_calendar_status`, `_ds_tick_ticker_restart`, `_sg_recover_ticker_connect`, and `_snapshot_stop_ticker` |
| Cross-midnight snapshot/settlement trigger resolution (exchange_clock.py) | `backend/api/helpers/exchange_clock.py:_effective_gate_rows_for_date` / `_anchor_snapshot_datetime` / `_effective_snapshot_day_offset` |
| Options expiry-curve cache (leg-curve cache, bypassed at eval_T<=0) | `backend/api/routes/options.py:_strategy_compute_curves` |
| generic_notice body (plain text, no origin line — see "Alert message format") | `event_agents.py:_render_deploy_sync` (pass-through) + producer `msg` in `background.py` |
| Alert channel set for a seeded agent | `backend/api/algo/alert_routing.py` (`_PER_SLUG_OVERRIDES`, `_TIER_DEFAULTS`, `resolve_channels`) — not the agent's spec |
| Alert identity header label ("Agent:" vs "Source: ... triggered ...") | `backend/shared/helpers/alert_utils.py:resolve_source` (SSOT) → `format_notification_header` / `dispatch_payload`; a producer sets `source_type="process"` + `source_name` on its log record (see "Alert identity SSOT" above) |
| Alert trailing tag (action / process / alert-agent / level hashtags) | `backend/api/algo/event_agents.py:_resolve_tag_labels` (shared by `_agent_tag_line` and `_agent_pill_html`) |
| Convert a direct-send alert path to log+agent (market status / postback cancel pattern) | Log via `_DISPATCH_LOGGER` with `alert_event`/`agent_id`/`agent_name` in `extra`. Do NOT pass `channels`: routing is `alert_routing.py`'s job, and `notify=` is retired (`0216d534`) → new seeded agent + renderer in `event_agents.py` (see "Alert-agent audit, all 4 waves" above) |
| Deploy-sync Telegram channel (dedicated bot/chat) | `event_agents.py:_send_telegram_deploy_html` + `CHANNELS["telegram_deploy"]` + `alert_routing.py` (`deploy-sync-alert` row); secrets `telegram_bot_token_deploy` / `telegram_chat_id_deploy` |
| Deploy script Telegram ping (no ntfy, no email) | `webhook/notify_deploy.py` |
| Forced email for action-required alerts | `event_agents.py:_apply_action_required_email_gate` (applied in `_dispatch_record_channels`) |
| Alerts tab: merge of `alert`-tagged log rows | `backend/api/routes/alerts.py:_build_log_alert_stmt` / `_log_event_to_alert` / `alert_history` |
| DSL-rendered email table cell wrap / styling (`format_html_table`) | `backend/api/algo/grammar_tokens/format_html_table.py:_html_table` (every `th`/`td` style literal). The alert email body is a separate helper in `alert_utils.py` |
| Derivatives Greeks / Risk card layout and header decoration, Legs dropdown width, St column on Legs view | `frontend/src/routes/(algo)/admin/derivatives/+page.svelte` (`.opt-kv-greeks`, `.opt-kv-greeks .kv-k-greek`, `.opt-kv-risk`, `.opt-kv-risk .kv-risk-colhdr`, `.cand-view-select`, `.cand-grid-no-state`, `legsTab` guards) + `CandidateLegRow.svelte` St cell |
| Plain-text Telegram send (no `parse_mode`) | `backend/shared/helpers/alert_utils.py:_send_telegram` / `_send_telegram_info` |
| Origin line on every alert | `backend/shared/helpers/alert_utils.py:format_notification_header` |
| Trailing action-agent/alert-agent tag (hashtag/pill) on every alert | `backend/api/algo/event_agents.py:_send_channel` (`_agent_tag_line`, `_agent_pill_html`, `_alert_agent_source_slug`, `_tag_token`) |
| Order display "Agent: manual"/"Agent: name" chip | `backend/api/routes/orders.py:_chase_row_to_info` (`agent_origin`, `_fetch_agent_name_map`) + `frontend/src/lib/order/OrderCard.svelte` |
| Visitor-report weekly Telegram cadence | `backend/api/background.py:_visitor_report_send_telegram_today` (called from `_visitor_log_once`, the market cycle's `visitor_log` task) |
| Action scope by trader role/user (cancel_all_orders, chase_close_positions) | `backend/api/algo/actions_live.py:_al_resolve_scope_accounts` / `_al_accounts_for_trader_role` / `_al_accounts_for_trader_user` |
| Agent DSL grammar (compile / decompile) | `frontend/src/lib/command/grammars/agents.js` + `consoleDispatch.js` (`updateConsoleAgent` sticky-false) |
| Saved-agent preamble execution (every-cycle / once / cooldown) | `backend/api/algo/agent_engine.py:_cycle_run_preamble` |
| Tab or reload shows blank instead of last-good data (SWR) | `frontend/src/lib/data/marketDataStores.svelte.js:ordersStore` (`createDataStore`); LogPanel tabs via `persistentCache.js` `cachedRead`/`cachedWrite` ([LogPanel.svelte:370](../../frontend/src/lib/LogPanel.svelte#L370)); derivatives strategy cache ([+page.svelte:4741](<../../frontend/src/routes/(algo)/admin/derivatives/+page.svelte#L4741>)); `underlyingSpotStore.svelte.js:loadUnderlyingSpots` Tier-2. Hydration never sits inside a `$derived`-read function (see "Reactive safety" under Key Patterns) |

---
