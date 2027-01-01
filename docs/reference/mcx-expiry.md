# MCX/expiry agents, auto-close, loss guards

Moved verbatim from CLAUDE.md on 2026-12-15 (see CLAUDE.md "Reference index"). Read when working on this area.

**MCX spot resolution — a transient 4a quote failure never swaps the contract (2026-10-25; commit `21f74618`)** — `_resolve_commodity_spot()` ([`options_helpers.py:191`](../../backend/api/routes/options_helpers.py#L191)) resolves the MCX future in priority order: option_symbol contract ([:209](../../backend/api/routes/options_helpers.py#L209)), then `expiry_hint` ([:213](../../backend/api/routes/options_helpers.py#L213)), then front-month ([:215](../../backend/api/routes/options_helpers.py#L215)). Step 4b is skipped whenever `resolved_via_option_symbol` is set ([:240](../../backend/api/routes/options_helpers.py#L240)); a 4a failure falls through to the caller's last-resort spot source.
- Invariant: a transient quote failure changes the price's availability, never which contract anchors it.
  Full history: CLAUDE_HISTORY.md.


**MCX agri close time — UNVERIFIED, and a known DTE inconsistency with the backend (2026-11-28; commit `6bd728b84`)** —
- `MCX_AGRI_CLOSE_TIME = { hour: 17, minute: 0 }` ([mcxCloseTime.js:169](../../frontend/src/lib/data/mcxCloseTime.js#L169))
  is applied by `resolveExpiryCloseDateTime(expiryIso, isMcx, isAgri)` ([:195-205](../../frontend/src/lib/data/mcxCloseTime.js#L195))
  for COTTON, MENTHAOIL and CPO (`MCX_AGRI_COMMODITIES`, [resolveUnderlying.js:313](../../frontend/src/lib/data/resolveUnderlying.js#L313)).
  The Chain tab's DTE chip passes `isAgri` ([OptionChainTab.svelte:392-393](../../frontend/src/lib/order/OptionChainTab.svelte#L392)).
- **UNVERIFIED.** The 17:00 value is not confirmed against an authoritative MCX circular. The code comment says so
  ([mcxCloseTime.js:158-167](../../frontend/src/lib/data/mcxCloseTime.js#L158)).
- **Known, unresolved inconsistency.** The backend has no agri branch. `_MCX_COMMODITIES` includes the agri roots
  ([derivatives.py:567-569](../../backend/api/algo/derivatives.py#L567)). `_close_time_for_row` routes every MCX row through
  `close_time_for_exchange("MCX", expiry)` ([derivatives.py:1087-1089](../../backend/api/algo/derivatives.py#L1087)), which
  returns the standard DST-aware non-agri close (23:30 or 23:55) and has no agri branch. So for COTTON, CPO and
  MENTHAOIL the Chain tab's DTE chip (17:00) and the backend Greeks/payoff DTE (23:30 or 23:55) can disagree.
  Needs an operator decision: confirm the agri close, then mirror it in the backend or document the difference.


**MCX virtual-root alias no longer flips between calendar-spread legs (2026-09-28)** — `_add_mcx_spot_anchors`'s Pass 2 ([background.py](../../backend/api/background.py)) aliases the canonical front-month from `list_active_futures(root, limit=1)`, because `_virtual_root_aliases` ([kite_ticker.py](../../backend/brokers/kite_ticker.py)) is keyed by token and two held legs of one root would otherwise race for the same symbol.
Invariant: any virtual root resolves to exactly one active contract token at any given time, for both options-anchored and pure-futures-only roots.
Full history: CLAUDE_HISTORY.md.


**Expiry-devolvement daily_book backfill (2026-11-28; commits `a14ea8037`, `b83be7dee`, `7f47e4349`)** — A delayed
pass backfills MCX devolved-future `daily_book` rows that land after the EOD snapshot.
- **Schedule.** `_ds_tick_expiry_devolve_backfill()` ([session_cycle.py](../../backend/api/background_tasks/session_cycle.py)), about 30 min after MCX close; one-per-session marker `task_markers.expiry_devolve_backfill_date` (`background_tasks`).
- **Candidates and gap diff.** Pure DB reads `_edb_query_mcx_positions_rows()` ([daily_snapshot.py](../../backend/api/algo/daily_snapshot.py)) and `_edb_mcx_expiring_accounts()` ([daily_snapshot.py](../../backend/api/algo/daily_snapshot.py)); a broker fetch only when an account holds an MCX option expiring that session.
- **Reuses the account's EOD stamp.** `_edb_existing_captured_at_for_account()` feeds `_upsert_rows(..., captured_at=...)`; a fresh `now()` would make the backfill the sole "latest batch" and hide the account's other positions. No existing batch: skip with WARNING. The stamp helper reads valid batches only, `ltp IS NOT NULL AND ltp > 0`.
- **Session-anchored tick.** Gate rows via `_effective_gate_rows_for_date("MCX", session_day)` (`background_tasks`), not today-anchored, so a Friday session isn't silently skipped after midnight.
- **Gap detection matches readers.** `_edb_existing_symbols_for_account()` counts a symbol as existing only if its `captured_at` is the account's max valid-batch stamp AND `ltp IS NULL OR ltp > 0`. Two simpler shapes were rejected in review.
- **Alert.** A backfilled write logs at ERROR, reaching `ERROR_AGENT` as action-required.
- **Known residual, open.** A flat (qty=0) row with `ltp=0` reads as missing and can be rewritten through the inherited `_upsert_rows` design, re-triggering the ERROR. Narrow in practice.
- Invariant: a backfilled row carries the account's own EOD stamp. A symbol counts as captured only when
  the readers would deliver it.

Full incident history: CLAUDE_HISTORY.md.

**Expiry auto-close — string-vs-date and exchange-gate bugs fixed and confirmed live on prod (2026-11-27 → 2026-11-29)** — The two defects this entry used to describe as "NOT yet functional" are both fixed:
- **Fixed: exchange gate read unset keys** (commit `bfaf48109`). `_exchange_gate_passes()` ([actions.py:209](../../backend/api/algo/actions.py#L209)) read flat `nse_open`/`mcx_open`, which `run_cycle` stores only under `context["segment_flags"]`; it now prefers `segment_flags` with fallback ([actions.py:163-188](../../backend/api/algo/actions.py#L163); root-cause note [agent_engine.py:918-930](../../backend/api/algo/agent_engine.py#L918)).
- **Fixed: string-vs-date expiry compare** (commit `ec22dde7e`). `OptionPosition.expiry` ([expiry.py:122](../../backend/api/algo/expiry.py#L122)) was assigned from `inst.get("expiry")` ([expiry.py:566](../../backend/api/algo/expiry.py#L566)), which arrives as a JSON string in conn-service mode, so `p.expiry == today` ([expiry.py:833](../../backend/api/algo/expiry.py#L833)) was always False and `scan_positions()` found zero expiring positions. Both confirmed live on prod.
- **But a SEPARATE date-approximation bug (D1) meant the condition gates and the real scan could still disagree on which day is the real expiry day for MCX/NFO** — fixed in commit `9e3bac549`. See the dedicated "Expiry condition gates must resolve the REAL instrument expiry, never the parser's approximation (D1)" entry below for the full defect and fix.

Full incident history: CLAUDE_HISTORY.md.

**Expiry condition gates must resolve the REAL instrument expiry, never the parser's approximation (D1, 2026-11-29; commit `9e3bac549`)** — `_is_exchange_expiring_exactly_today()` ([metric_is_expiry_preclose_alert_window.py](../../backend/api/algo/grammar_tokens/metric_is_expiry_preclose_alert_window.py)) and `_scope_positions_expiring_today()` ([scope_positions_expiring_today.py](../../backend/api/algo/grammar_tokens/scope_positions_expiring_today.py)) decided "is this symbol expiring today" by comparing `ctx.now` against `parse_tradingsymbol(sym)['expiry']` — the parser's own best-effort monthly-expiry GUESS (documented as "best-effort for monthly" in that function's own docstring, `derivatives.py:parse_tradingsymbol`). `ExpiryEngine.scan_positions()` ([expiry.py:945](../../backend/api/algo/expiry.py#L945)) filters on the REAL instrument expiry read from the instruments cache. The two routinely disagree for MCX options whose real expiry doesn't fall on the parser's assumed weekday (confirmed case: GOLD's real December 2026 option expiry is 2026-12-31; the parser's `_last_friday(2026, 12)` approximation is 2026-12-25) — so the pre-close alert, the auto-close action and the morning preview (all three gate on `_is_exchange_expiring_exactly_today()`/`_expiry_preclose_exchanges()`) and the MCX/NFO risk alerts (both feed off `_scope_positions_expiring_today()`) could open their condition on a day the real scan finds nothing, while the real expiry day itself got a different, wrong answer from the approximation.
- **Fix.** Both resolvers now call `_real_expiry_date_for_symbol(symbol)` (new shared helper, [grammar.py](../../backend/api/algo/grammar.py), placed next to `_parsed_or_none` for the same "shared helper imported by all" reason) FIRST, falling back to the parser's approximate `parsed['expiry']` only on a genuine cache miss (cold instruments cache, or a purged/delisted contract). The helper reuses the exact same O(1), pure, never-fetches-or-blocks lookup mechanism `expiry.py:_mcx_devolvement_future_symbol` already uses — `cache.peek_stale("instruments")` + `_instrument_index(items).get(sym)` — never a second, independently-reimplemented lookup.
- **Propagation.** The morning-preview window (`metric_is_expiry_morning_preview_window.py`) and the auto-close action's own narrowing (`actions_live.py:_action_live_expiry_auto_close` via `_expiry_preclose_exchanges`) both call `_is_exchange_expiring_exactly_today()`/`_expiry_preclose_exchanges()` directly, so the fix reaches them with no further edit. `scope_positions_expiring_today_nfo.py` and `scope_positions_expiring_today_mcx_unhedged.py` both call `_scope_positions_expiring_today()` as their first step, so they inherit the fix the same way.
- **Why the existing tests missed this.** The pre-fix test suites built `ctx.now`/the synthetic row's expiry FROM THE SAME PARSER (`parse_tradingsymbol`) the resolver itself used, so a parser-approximation bug could never surface — the test and the code under test shared the same wrong answer. The regression test below builds its fixture from the REAL, independently-confirmed instrument expiry instead.
- Tests: [test_expiry_preclose_real_expiry_divergence.py](../../backend/tests/test_expiry_preclose_real_expiry_divergence.py) (the real-vs-approximate GOLD Dec-31/Dec-25 divergence case, both resolvers, both directions, plus the cold-cache fallback).
- Invariant: a condition-gate resolver deciding "is this symbol expiring today" must resolve the SAME real
  per-contract expiry `ExpiryEngine.scan_positions()` itself filters on — never `parse_tradingsymbol()`'s
  approximate monthly-expiry guess alone. The approximation is a fallback for a genuine cache miss only,
  never the primary source of truth for a real-money expiry-day decision.

Full incident history: CLAUDE_HISTORY.md.

**Close a short option at 75% of premium captured (#223, was the 90% agent)** — `exit-tp-short-option` (one agent; the
old slug `exit-tp-short-option-90` is renamed in place, same row id, by `_ae_rename_profit_exit_agent`) stages a HELD
`AlgoOrder` (`HoldCategory.AGENT_CLOSE`) per matching short option leg when `short_option_gain_from_entry_pct >= 75`.
- **Switch:** `close_position(autorelease=..., hold_min=15)`. Off by default: held until released or cancelled, cleared at
  session end by the held sweep. On: released after `hold_min`. Without the params a `require_release` agent keeps
  `release_timeout_minutes`. Rules: `backend/api/algo/profit_hold.py`. A change of the switch does not move rows already HELD.
- **Legs expiring today** never match (the expiry close agent owns them), nor, on a live tick, legs whose real expiry
  is not in the instruments cache yet. A hold already staged for such a leg is not
  auto released. The expiry agent does not take over a held or released order of another agent.
- **Auto release** re-checks the target on fresh positions and quote; below it, or unreadable, the row stays HELD and is
  checked again on each sweep.
- **Every release** (operator or auto) of an `agent_close` row stays HELD while any order works on the symbol, or the
  broker order book cannot be read. Expiry closes never read the book here.
- **Seed:** the migration sets the new values only on a stock row (conditions and actions as shipped); an edited row is
  only renamed. Tests: `backend/tests/test_profit_hold_223.py`, `test_exit_tp_short_option_90_sprint4.py`.
- **Mechanics.**
  - Fan-out scope `positions.any_symbol`; `_latch_key` keys on `tradingsymbol` too. The condition is one leaf
    (`short_option_gain_from_entry_pct`, `e7563522`), avoiding the `all[]` cross-join gap.
  - **Open gap, deliberately unfixed:** `agent_evaluator._eval_all`'s cross-row join recognises only `'acct'`/`'und'`, so an
    `all[]` of two leaves over `positions.any_symbol` can carry a leg through on account alone (pinned by
    `TestSpikeAAndCrossJoinBlindSpot` in `test_sprint1_autoclose_foundation.py`). Fixing `_eval_all` was out of scope.
  - `_dispatch_live_action` intercepts only when `agent.require_release is True` (never truthiness), before the real handler,
    live branch only. `require_release`/`release_timeout_minutes` are absent from `update_agent`'s PUT and
    `_AI_REFINE_WRITABLE_FIELDS`: only creation or a direct DB/admin action can set them.
  - Operator-cancel suppression `_al_agent_close_recently_cancelled_this_session` (`status == 'CANCELLED' AND broker_order_id == ''`,
    session-scoped via `expiry_freeze.session_date_of`); lookup failures fail toward staging.
  - Auto-release scan `background.py:_task_agent_close_auto_release` → `release_held_order` (`2421034e`). Kill switch is
    `agent.status != 'inactive'`, not `== 'active'`: a fired persistent agent sits in `'cooldown'`.
  - Seed: `cooldown_minutes: 0` (agent-level cooldown would block a second leg); `trade_mode: "live"` explicit;
    `_ae_build_agent_row` reads `require_release`; restart sync is one-directional (False→True, `_ae_sync_require_release_fail_safe`).
  - Rich-alert enrichment `_v2_exit_tp_short_option_enrichment` is additive and conditional ("if staged"); one fire produces two
    alerts by design (this one plus `_al_send_agent_close_hold_alert`).
  - `$row` binding is a documented exception in `test_agent_action_fanout.py` (scoped by slug).
  - Tests: `test_sprint1_autoclose_foundation.py`, `test_agent_action_fanout.py`.
- Invariant: a `close_position` fired by a `require_release=True` agent never reaches the broker
  without first being staged as a HELD row for operator review; it releases by itself only when
  its switch or `release_timeout_minutes` says so, re-verifying the live position. Across all 4 sprints,
  zero changes touched `template_attach.py` or any Bracket/GTT code path (confirmed via
  `git diff --name-only <pre-plan-base>..HEAD`).

Full incident history: CLAUDE_HISTORY.md.

**Part C — `expiry-day-itm-auto-close` release, netting and CANCEL_FAILED re-verification (2026-11-23)** —
Follow-up to the profit-target entry above: this agent also covers `EXPIRY_CLOSE`, not only `AGENT_CLOSE`.
- **Fixed P0: the action never closed anything.** `_al_expiry_context_shim` ([actions_live.py]) and
  `_v2_expiry_context_shim` ([agent_engine.py]) omitted `.now`, so `_scope_positions_expiring_today()` silently
  failed every row. Both now read `context["now"]`.
- **`EXPIRY_CLOSE` holds get a real `auto_release_at`.** `ExpiryEngine.close_positions()` accepts `release_policy`
  (as first built: `{"after_min": 30, "floor_tier": "high"}`, passed by `_action_live_expiry_auto_close`; since 2026-12-26 the policy comes per cycle from `expiry_cycles.cycle_release_policy`: cycle 1 hold 30 minutes at MED, cycle 2 hold 10 minutes at HIGH). `_task_agent_close_auto_release`
  (`background.py`) sweeps `{"agent_close", "expiry_close"}` via `_agent_close_auto_release_sweep_once(now=...)` and checks
  `result.get("ok")`. A HELD row with no `agent_id` is never staged. the morning expiry-check loop is removed;
  the real close was owned by `expiry-day-itm-auto-close` and is owned by `expiry-close-cycles` since 2026-12-26 (#127).
- **Netted-residual release.** `position_matches` checks sign and magnitude, not gross equality, because an expiry hold's
  `quantity` is the netting residual (`abs(pos.residual_qty)`).
- **MCX netting partner.** Current rule: the earliest listed future whose own expiry is on or after the option's
  (see "MCX option-to-future resolution" below; the earlier "same contract month" wording is superseded). `_future_matches_option_devolvement()`
  filters `futs` per group to that contract.
  - **NTM legs are never used to net away risk**, from either side of a pair. Checked symmetrically in `_best_opt_partner`.
    Carve-out: `_exp_opt_same_contract` (identical strike and type) still nets. `_best_fut_partner` refuses an NTM option outright.
- **`CANCEL_FAILED` no longer blocks forever.** `_exp_leg_in_flight_this_session` still blocks on `HELD`/`OPEN`. When every
  unresolved row from the session is `CANCEL_FAILED`, `_exp_verify_cancel_failed_leg()` re-checks broker truth
  (`get_broker_order_truth`/`apply_order_truth`). Terminal → no longer blocking. Still resting with no active chase, or truth
  unavailable → stays blocking and alerts (action-required, `bypass_gates=True`, deduped per row for the process lifetime).
- **Fixed 2026-11-24 (audit finding #1).** A cancelled (not released) EXPIRY_CLOSE HELD row now goes through
  `_al_agent_close_recently_cancelled_this_session()` (reusing the AGENT_CLOSE mechanism, `expiry.py:1434-1457`) before
  re-staging, so it no longer blindly reappears at the next re-scan. The lookup is product-aware since 2026-12-31 (#110 G14): a cancel on one product's
  leg no longer suppresses another product's leg of the same symbol and side.
- **`chase_tiers.py` extracted** as a zero-import tier table, so `order_hold.py:_floor_minutes_for_tier()` reads the same
  table as `orders_helpers.py:_live_chase_config()` without pulling litestar/msgspec into its import graph.
- Tests: `test_expiry_close_release_part_c.py`, `test_expiry_close_release_e2e.py` (real condition → real action → real staging
  and sweep → real `release_held_order()`; only the broker boundary and `chase_order()` mocked), `test_order_release.py`, `test_expiry_logic.py`.
- Invariant: an `EXPIRY_CLOSE` hold always gets a real, resolved `auto_release_at` or is refused at
  stage time — never silently persisted with no deadline. A release's position check accepts a
  partially-netted residual, never only an exact gross-quantity match. An MCX netting partner must
  be the SPECIFIC contract the option would actually devolve into — *amended 2026-11-28: this is
  the earliest listed future with expiry on/after the option's own, NOT always the same contract
  month — see "MCX option-to-future resolution unified on one real rule" below* — and an NTM leg is
  never used to net away risk from either side of a pair.

Full incident history: CLAUDE_HISTORY.md.

**MCX option-to-future resolution — one shared rule (2026-11-28)** — An MCX option's underlying/devolvement future is the
EARLIEST listed future for the same root whose own expiry is on or after the option's real expiry. This equals "same month"
for every verified monthly-cycle commodity (CRUDEOIL, CRUDEOILM, NATURALGAS, NATGASMINI, COPPER, ZINC, MCXBULLDEX). It differs for
GOLD/GOLDM/SILVER/SILVERM, whose futures trade on a wider cycle (a December GOLD option devolves into the February future). No
commodity name is special-cased. Evidence: a live instruments-cache sweep (17,260 MCX option contracts) and put-call parity on
live GOLD/SILVER quotes. The prior "same contract month" rule (Part C) was wrong for these four roots.
- **Shared core and callers.** `resolve_mcx_option_underlying_future(root, option_expiry, items)` in [derivatives.py] is the pure rule, over `_mcx_futures_by_root_index()`. It is never fed `parse_tradingsymbol()`'s approximate "last Friday" expiry (CRUDEOIL's approximate 2026-12-25 vs real 2026-12-18 would roll wrongly). Every caller first resolves the option's real expiry via an exact instrument-cache lookup. Callers: `lookup_future_for_option`/`_resolve_monthly_option_future` (MCX branch; a row miss falls through to naive same-month), `option_underlying_quote_key`/`_mcx_nearest_future_symbol(option_symbol=)`, `expiry._mcx_devolvement_future_symbol` (reads the real expiry via non-blocking `cache.peek_stale("instruments")`), `expiry._future_matches_option_devolvement` (exact-string compare). `lookup_mcx_future_for_expiry` ([options_helpers.py]) is deliberately unchanged (already correct). The NSE/NFO branch is untouched.
- **Netting fails closed.** A farthest-listed fallback is never a netting partner (`target.x < option.x` check). `_mcx_devolvement_future_symbol` fails closed on a cold instruments cache; `_action_live_expiry_auto_close` ([actions_live.py]) prewarms `derivatives._load_instruments_items()` before `scan_positions()`. `classify_from_context()`'s approximate `OptionPosition.expiry` is never trusted for this decision.
- **Cache identity.** `_instrument_index`/`_mcx_futures_by_root_index` honour a hit only when `entry[0] is items`, since a bare `id(items)` can be reused and serve a stale index.
- **Propagation.** `positions.py` `_compute_greeks` sets `row.underlying_ltp` from `option_underlying_quote_key`, so GOLD/GOLDM/SILVER Greeks, IV and spot anchors move by the real futures basis (about ₹2,100 on GOLD). This is the fix taking effect.
- **Open residuals (flagged, not fixed):**
  - Per-root `spot_prices` (`background.py:_bg_build_underlying_keys`, `paper.py:_paper_register_underlying`, read by `expiry.classify_from_context()`) can now collide across two held months of the same root. The live auto-close path is unaffected. Operator decision needed (key by `(root, month)` or read each row's own `underlying_ltp`).
  - `_commodity_spot_4b` walk-forward fallback ([options_helpers.py]) can quote the naive same-month symbol, which for GOLD/GOLDM/SILVER/SILVERM can be a real but wrong contract.
  - `/analytics` and `/strategy-analytics` ([options.py]) approximate-expiry fallback could roll a verified-monthly root past its real future. Pre-existing.
  - Frontend: `pageLoad.js:resolveAnchorPollSpot()` month-token match falls through to the first candidate for mixed-month GOLD/GOLDM/SILVER/SILVERM baskets — unrelated to, and not fixed by, the display-consistency fix below (that fix is downstream of this one, not a duplicate).
- **Fixed 2026-12-02 — display consistency across every underlying-spot surface.** The residual above about the frontend not knowing each leg's resolved contract is closed: `PositionRow.underlying_anchor_contract` ([schemas.py](../../backend/api/schemas.py)) carries the resolved futures tradingsymbol (e.g. `"GOLD27FEBFUT"`) `underlying_ltp` was priced against, stamped alongside it in `_enrich_position_greeks` ([positions.py](../../backend/api/routes/positions.py)) from the SAME `option_underlying_quote_key()` call — MCX-option rows only, `None` whenever `underlying_ltp` is. The real anchor is now also ticker-subscribed: durably every cycle via `_add_mcx_spot_anchors()` ([background.py](../../backend/api/background.py), a plain subscription pair, never into the virtual-root `aliases` dict), and as a request-path backstop via `_subscribe_mcx_anchor_contracts_nowait()` ([positions.py](../../backend/api/routes/positions.py), live path only).
  - **Frontend.** `payoffSpot`'s own live-tick-first tier chain (live tick on anchor → `strategy.spot` → front-month) is extracted into `resolveAnchorContractSpot()` ([resolveUnderlying.js](../../frontend/src/lib/data/resolveUnderlying.js)), reused by every surface instead of each one independently falling back to front-month. `underlyingQuote()` (feeding the Legs-grid underlying-anchor row, the Snapshot row and the payoff) prefers a held position's real anchor via `pickHeldAnchorContract()`/`resolveDisplayUnderlyingTs()`. `underlyingSpotStore.svelte.js`'s `getUnderlyingSpot()`/`pickUnderlyingSpot()` (NavStrip, Pulse) and `pulseLoad.js`'s `collectUnderlyings()` (an independent same-month heuristic with the identical bug class) get the same fix. A root with no held position is unaffected — front-month fallback preserved exactly.
  - Tests: `test_positions_snapshot_enrichment.py`, `test_background_spot_anchors.py`, `resolveUnderlying.test.js`, `expiryPnl.test.js`, `pulseLoad.test.js`, `derivatives_payoff_legs_anchor_contract_parity.spec.js` (end-to-end: Payoff overlay spot and Legs anchor-row LTP both read the real anchor tick, not front-month).
  - Invariant: every surface displaying an MCX commodity's underlying spot for a HELD position reads the SAME real settlement-anchor contract the Payoff chart's own pricing already uses — never an independently-derived front-month guess. Only an unheld/browsing-only root (no position) still shows front-month, which remains correct there (no anchor to prefer).
- Tests: `test_mcx_bimonthly_option_underlying_spot_key.py`, `test_mcx_option_future_resolver_unification.py`,
  `test_expiry_close_release_part_c.py`, `test_options_spot.py`, `test_expiry_logic.py`; `backend/tests/conftest.py` `_reset_mcx_instrument_indexes` autouse fixture.
- Invariant: an MCX option's real underlying/devolvement future is resolved by ONE shared function,
  from real listed instrument data, never from an approximate symbol-derived date and never from a
  hardcoded commodity-name list. Whenever the option's own row is listed and a real future genuinely
  qualifies, all three resolvers — the async quote/pricing path, the sync quote-key path, and the
  sync netting path (used by both `scan_positions()` and `classify_from_context()`) — agree on
  IDENTITY. This is narrower than "always agree": on a cold instruments cache, an option no longer
  listed, or no future actually qualifying, the two quote-facing paths degrade to a best-effort
  naive-same-month answer (by design — some answer beats none for a display/pricing fallback) while
  the netting path fails closed to no-match (by design — a real-money decision must never accept a
  guess). These degraded answers can differ from each other by design; that is not a bug.

Full incident history: CLAUDE_HISTORY.md.

**Positions loss guard — grouped alert body (2026-11-06; commits `f38db207`, `dc9969c7`)** — The `loss-positions-total`
day_val floor (−₹100,000), drawdown-gated rate leaves and 45-min cooldown from this entry are SUPERSEDED for
`loss-positions-total` by the 2026-11-28 theoretical redesign below. The co-firing leaf grouping below is still live.
- **Grouped alert body.** `_ae_group_alert_rows()` ([agent_engine_rich_alert.py:802](../../backend/api/algo/agent_engine_rich_alert.py#L802)) groups rows built in
  `_v2_send_rich_alert` ([agent_engine.py:582](../../backend/api/algo/agent_engine.py#L582)) by `(section, scope)` before `_tg_alert_body`
  ([alert_utils.py:1891](../../backend/shared/helpers/alert_utils.py#L1891)) and `_email_alert_body` ([alert_utils.py:2252](../../backend/shared/helpers/alert_utils.py#L2252)).
  A merged value shows only when every member agrees; otherwise a bare `xN` count, with per-leaf values via
  `_tg_rule_line(show_own_pnl=...)` ([alert_utils.py:1823](../../backend/shared/helpers/alert_utils.py#L1823)). Single-leaf alerts render unchanged.
  ntfy's repeat mechanism is untouched, but the count is no longer 3: it is `alerts.urgent_repeat_count` (default 1, [settings.py:100](../../backend/shared/helpers/settings.py#L100); 2026-12-14, see the ntfy entry below).
- **Removed.** The guard-alert `extra` account masking in `_fire_guard_alert()` went with Bracket/Template/GTT (T3.1, 2026-11).
- Tests: `backend/tests/test_loss_positions_total_drawdown_gate.py` (retired scenario classes; migration helper still valid), `backend/tests/test_alert_row_grouping.py`. No test file named `test_fire_guard_alert_extra_masking.py` exists.
- Superseded-logic pointers, kept for reference: `_LOSS_AGENTS` `loss-positions-total` [agent_engine.py:2316](../../backend/api/algo/agent_engine.py#L2316); `day_pct` margin basis [grammar.py:696](../../backend/api/algo/grammar.py#L696); drawdown gate [agent_engine.py:2332-2341](../../backend/api/algo/agent_engine.py#L2332); `metric_max_drawdown_pnl.py` (grammar_tokens); migration [agent_engine.py:2980](../../backend/api/algo/agent_engine.py#L2980), [:2966](../../backend/api/algo/agent_engine.py#L2966), [:3045](../../backend/api/algo/agent_engine.py#L3045); `_fire_guard_alert()` masking at [template_attach.py:296](../../backend/api/algo/template_attach.py#L296) (removed).
- Invariant: a critical loss guard never treats a rate-of-change move as noise unless the book is up and
  has not given back a meaningful amount from its session peak. A grouped alert never shows one merged
  number unless its members agree. A structured `extra` value that carries an account is masked at its
  producer.

Full incident history: CLAUDE_HISTORY.md.

**Portfolio-wide divergence guard — one total, not per-underlying (2026-12; supersedes the 2026-11-26 per-underlying signed design)** — `loss-positions-underlying-divergence` (slug kept) is now a single PORTFOLIO-WIDE guard. Its condition reads one TOTAL row (`positions.total`), never each underlying. The `market − theoretical` value is summed across every held F&O underlying; only the adverse (negative) direction fires. The theoretical leg is the frozen-vol Black-Scholes/Black-76 reprice, so theta/vega bleed is covered. A raw intrinsic-value rate was rejected: it reads flat on short-premium books bleeding theta. Condition, at [agent_engine.py:3527-3534](../../backend/api/algo/agent_engine.py#L3527): `all[underlying_loss_divergence_total_signed<=-500000, any[divergence_total_rate_abs<=-10000, divergence_total_rate_pct<=-0.25]]`.
- **Leaf 1 — level.** `underlying_loss_divergence_total_signed` resolves to `_portfolio_underlying_divergence_total()` ([metric_underlying_loss_divergence_total_signed.py:91](../../backend/api/algo/grammar_tokens/metric_underlying_loss_divergence_total_signed.py#L91)). Threshold −₹5,00,000.
- **Leaf 2 — rate.** `divergence_total_rate_abs` (₹/min, threshold −10000) and `divergence_total_rate_pct` (% per minute of the TOTAL margin base, threshold −0.25) read the `PORTFOLIO_DIVERGENCE_RATE_KEY` bucket ([grammar.py:931](../../backend/api/algo/grammar.py#L931)) through `ctx.rate_abs`/`ctx.rate_pct` ([metric_divergence_total_rate_abs.py](../../backend/api/algo/grammar_tokens/metric_divergence_total_rate_abs.py), [metric_divergence_total_rate_pct.py](../../backend/api/algo/grammar_tokens/metric_divergence_total_rate_pct.py)). The rate tracks the change in the divergence total itself, not raw market burn.
- **Shared walk (design point).** `_underlying_divergence_by_underlying()` ([metric_underlying_loss_divergence_total_signed.py:45](../../backend/api/algo/grammar_tokens/metric_underlying_loss_divergence_total_signed.py#L45)) is the ONE per-underlying walk. The metric's sum (skips, never zero-fills, an unresolved underlying; `None` only when nothing resolved) and the writer's composition-guard set (`_portfolio_underlying_divergence_contributing()`, [:114](../../backend/api/algo/grammar_tokens/metric_underlying_loss_divergence_total_signed.py#L114)) both call it. "Which underlyings are available this tick" therefore cannot drift between the number and its rate window. Same precedent as the `loss-positions-total` shared walk above.
- **Rate-history writer.** `_update_portfolio_divergence_total_history()` ([agent_engine_pnl_history.py:615](../../backend/api/algo/agent_engine_pnl_history.py#L615)) appends `(now, value, pct)` each tick. `pct` is `value ÷ account_margin_base(TOTAL)`, and `None` (never 0) without margin data. It skips a closed-market tick, an empty position book, or a partial-outage `sum_positions`. Composition guard: the bucket clears when either the leg set `(symbol, qty)` or the contributing-underlying set changes. It is called once per tick through `_ae_dispatch_divergence_total_history_writer()` ([agent_engine_pnl_history.py:703](../../backend/api/algo/agent_engine_pnl_history.py#L703)) from `run_cycle` ([:7808](../../backend/api/algo/agent_engine.py#L7808)). That wrapper is try/except, so a writer failure never aborts other agents' evaluation.
- **Scope and cooldown.** Scope `positions.total`, reusing `scope_positions_total.py`. `cooldown_minutes=30`, up from 0. The old 0 existed only to stop one underlying's cooldown from silencing another underlying's breach. With one portfolio-wide latch there is no second key to silence, so that rationale is gone. 30 matches the file's stock `_LOSS_AGENT_DEFAULTS` value. It was chosen over `loss-positions-total`'s 45 because this agent's rate leaf is tuned tighter (−₹10k/min versus −₹6k/min).
- **Migration.** `_ae_apply_content_matched_cond_migration()` ([agent_engine_seed_sync.py:402](../../backend/api/algo/agent_engine_seed_sync.py#L402)) upgrades two old shapes, each value-matched byte-for-byte: the 2026-10-22 unsigned shape (`_AE_CONTENT_MATCHED_COND_MIGRATIONS`, [:5066](../../backend/api/algo/agent_engine.py#L5066)) and the 2026-11-26 signed per-underlying `-100000` shape (`_LOSS_POSITIONS_UNDERLYING_DIVERGENCE_PRE_TOTAL_COND`, [:5163](../../backend/api/algo/agent_engine.py#L5163), branch at [:5216](../../backend/api/algo/agent_engine.py#L5216)). Both sync `name` and `description` through `_ae_sync_loss_positions_underlying_divergence_identity()` ([agent_engine_seed_sync.py:479](../../backend/api/algo/agent_engine_seed_sync.py#L479)). Cooldown: a row already migrated on 2026-11-26 sits at `cooldown_minutes=0`, and its 0→30 bump happens inside the explicit `_LOSS_POSITIONS_UNDERLYING_DIVERGENCE_PRE_TOTAL_COND` branch ([:5216-5220](../../backend/api/algo/agent_engine.py#L5216)), gated on the conditions match, not on a value check. A never-migrated stock row at `cooldown_minutes=10` is bumped by `_ae_sync_divergence_cooldown()` ([agent_engine_seed_sync.py:762](../../backend/api/algo/agent_engine_seed_sync.py#L762)), value-gated on `== 10`. An operator-customized row is left alone, and `status` is never force-synced.
- **Ship status.** The BUILTIN entry sets no `status`. It inherits `status="active"` from `_LOSS_AGENT_DEFAULTS` ([agent_engine_specs.py:483](../../backend/api/algo/agent_engine_specs.py#L483)). Its description contains no "Ships INACTIVE" phrase, so the safety-critical force-inactive path does not apply. This guard ships ACTIVE, unlike `loss-positions-total`.
- **Retained per-underlying tokens.** `underlying_loss_divergence_signed` ([metric_underlying_loss_divergence_signed.py](../../backend/api/algo/grammar_tokens/metric_underlying_loss_divergence_signed.py)) and `positions.any_underlying` ([scope_positions_any_underlying.py](../../backend/api/algo/grammar_tokens/scope_positions_any_underlying.py)) were KEPT, not deleted. They remain catalog-registered DSL tokens in [agent_grammar.yaml](../../backend/config/grammars/agent_grammar.yaml) that custom agents can author against. No BUILTIN agent reads them now.
- **Known open, not corrected.** Three places still cite the unsigned `underlying_loss_divergence` token, which has no catalog row in [agent_grammar.yaml](../../backend/config/grammars/agent_grammar.yaml): the docstring example at [agent_evaluator.py:575](../../backend/api/algo/agent_evaluator.py#L575), the `description` at [agent_grammar.yaml:673](../../backend/config/grammars/agent_grammar.yaml#L673), and [metric_underlying_loss_divergence_signed.py:6](../../backend/api/algo/grammar_tokens/metric_underlying_loss_divergence_signed.py#L6). `_AE_CONTENT_MATCHED_COND_MIGRATIONS` keeps its pre-redesign literal on purpose. Leaf 1 inherits the qty=0-leg gap in `_underlying_theoretical_loss` (metric file docstring, lines 61-69): an underlying with one open leg and one Kite-retained qty=0 leg drops out of the total.
- **Expiry risk alerts.** `expiry-nfo-risk-alert`/`expiry-mcx-risk-alert` cooldown is 240 min, with per-leg enrichment `_v2_expiry_risk_alert_enrichment()` ([agent_engine.py](../../backend/api/algo/agent_engine.py)) grouped by real expiry date.
- Invariant: a direction-aware ("toward/away from X") redesign of a rate-of-change alert must
  reuse a metric that already accounts for time-value/theta decay (the Greeks-model-predicted
  path), never a raw spot-only intrinsic-value re-derivation — the latter is structurally blind to
  decay bleed. The portfolio total and its rate window read one shared per-underlying walk, so an
  unresolved underlying is skipped (never zero-filled) and a change in availability restarts the
  rate window. An agent-level cooldown gate must never be the only noise control on a fan-out
  (per-underlying/per-account) scope, so fan-out agents keep `cooldown_minutes=0` plus the per-leaf
  escalation gate. This agent is single-key now (one portfolio-wide latch, no fan-out), so
  `cooldown_minutes=30` is safe here.
- Tests: [test_loss_positions_underlying_divergence_total_redesign.py](../../backend/tests/test_loss_positions_underlying_divergence_total_redesign.py)
  (26 tests: `TestUnderlyingDivergenceByUnderlying`, `TestPortfolioDivergenceTotalHistoryWriter`,
  `TestTheoreticalLossMetricsSetIncludesDivergenceTokens`, `TestMigrationRoundTrip`,
  `TestEndToEndRealBuiltinAgentFires`); [test_loss_agents.py](../../backend/tests/test_loss_agents.py)
  (`cooldown_minutes == 30` asserts at L750 and L766; `TestDivergenceAgentSignedConditionMigration`
  at L810-870, which asserts a stock row upgrades to `underlying_loss_divergence_total_signed` at
  `-500000`); [test_underlying_loss_divergence_tokens.py](../../backend/tests/test_underlying_loss_divergence_tokens.py)
  (`TestFixDCrossUnderlyingCooldownSilencing`, asserts `cooldown_minutes == 30` at L500).

Full incident history: CLAUDE_HISTORY.md.

**`loss-positions-total` — pure F&O theoretical loss, three leaves (2026-11-28; SHIPS INACTIVE)** — The guard no longer reads
market P&L. Equity-only books never fire it, by design (operator-approved tradeoff; `TestEquityOnlyBookNeverFires` in
[test_loss_positions_total_theoretical_redesign.py](../../backend/tests/test_loss_positions_total_theoretical_redesign.py)). Every leaf
comes from the frozen-vol Black-Scholes/Black-76 reprice, not spot-only intrinsic value.
- **Leaf 1 `theoretical_total_loss`** is since-ENTRY, a LEVEL: `Σ live_qty × (model_price_now − avg_cost)`, threshold −200000.
- **Leaf 2 `theo_total_rate_abs`/`theo_total_rate_pct`** is a rate, gated on leaf 1 having crossed:
  `all[theoretical_total_loss<=-200000, any[theo_total_rate_abs<=-6000, theo_total_rate_pct<=-0.25]]`. A recovering rate cannot satisfy `<=`.
- **Leaf 3 `theoretical_daily_loss`** is a DELTA since this morning's frozen baseline (`alert_state['underlying_theo_baseline']`).
- **Shared walk.** Leaves 1 and 3 share `grammar._underlying_theo_legs_since_baseline_and_entry` / `_theo_leg_since_baseline_and_entry`. A
  missing, NaN or non-positive `average_price` makes only leaf 1 unavailable for that underlying, never `avg_cost=0`. Leaf 1 scales by the
  LIVE qty via the per-unit delta, so partial closes and adds are handled. Leaf 3 keeps the baseline's frozen qty.
- **Leaf 2 history.** `agent_engine._update_portfolio_theo_total_history` feeds the `PORTFOLIO_THEO_TOTAL_RATE_KEY` bucket each tick (wrapped in try/except).
  A composition guard clears it on any trade (`_portfolio_theo_total_composition()`) or any underlying availability flip (`grammar._portfolio_theoretical_contributing_underlyings()`).
- **Known limits and open flags.**
  - Ships INACTIVE on prod and dev. The migration does not force-sync `status`.
  - **2026-12-14 (operational, not a code change):** found ACTIVE on prod, contrary to the line above.
    It fired 7 times on 2026-12-11 (21 ntfy pushes, the 3× repeat; see the 2026-12-14 ntfy entry
    below) and was deactivated on 2026-12-14 by operator decision.
  - Leaf 1 RE-FIRES on the first tick of every new session while the book stays past −200000, because the latch is wiped at rollover. Within one session, a repeat fire after the 45-min cooldown needs the value to move a further |threshold| (200000) worse, i.e. about −400000 (`_v2_leaf_should_fire`, [agent_engine.py:181](../../backend/api/algo/agent_engine.py#L181)). Open: a separate backend fix to this escalation step was in flight and had not landed when this was written; re-check this sentence if it lands.
  - Leaf 1 starts each session near today's mark-to-market and diverges from market only as spot and time move with σ frozen.
  - Leaf 2 is blind for about 15 minutes after any trade (`windowed_rate()` needs ≥3 samples over ≥80% of the window).
  - Frozen σ cannot see vega moves. A pure IV-spike loss fires nothing (`TestFrozenSigmaCannotSeeVegaMoves`).
  - Unfixed pre-existing gap in `underlying_theoretical_loss`/`underlying_loss_divergence_signed`: a qty=0 leg makes the whole underlying None (`TestUnderlyingTheoreticalLossQtyZeroLegGapConfirmed`). The new walk does not inherit it.
  - Thresholds: leaf 1 −200000, leaf 2 −6000 / −0.25 (rate, gated on leaf 1), leaf 3 `theoretical_daily_loss` −100000. All may need operator tuning against real theoretical values.
- **History writer and composition guard.** `agent_engine._update_portfolio_theo_total_history` is the leaf 2 writer
  (see above). `_theo_safe_qty()` guards NaN quantities so a malformed row never aborts other agents' ticks.
- **Render.** `_THEORETICAL_LOSS_METRICS` shows the metric's own value and suppresses the market "by und:"/"rate:" enrichment.
  `_v2_dedup_exact_matches()` (applied at `_cycle_evaluate_agent`) collapses the leaf-1 duplicate that leaf 2's gate produces. Matches are keyed
  on `tradingsymbol` too, so a genuine per-row fan-out keeps every leg; matches with no `'metric'` key are never deduped.
- **Migration.** `_AE_CONTENT_MATCHED_COND_MIGRATIONS["loss-positions-total"]` ([agent_engine.py](../../backend/api/algo/agent_engine.py))
  upgrades a row still at the drawdown-gated shape. `_ae_sync_loss_positions_total_description()` syncs the stale description, slug-scoped.
  `status` is never force-synced. The ancient pre-drawdown migration (`_ae_is_stale_loss_positions_total_cond`) is unchanged.
- **Skip policy.** A leg's reprice failure makes its WHOLE underlying unavailable, never a partial sum. A gapped underlying is skipped, not zero-filled, when summing the total.
- Tests: [test_loss_positions_total_theoretical_redesign.py](../../backend/tests/test_loss_positions_total_theoretical_redesign.py),
  `test_loss_agents.py`, `test_agent_action_fanout.py`, `test_baseline_gap_loss_guard_blind_spot.py`, `test_loss_positions_total_drawdown_gate.py` (migration helper only).
- Invariant: this guard never reads market P&L (`day_change_val`/`pnl`/`day_change_percentage`)
  again. Every leaf's value is a frozen-vol theoretical reprice or a rate of one. A gapped
  underlying is skipped, never zero-filled, and a single bad leg takes down only its own
  underlying, never the whole portfolio sum. A missing/invalid `average_price` is never coerced
  to a fabricated loss. The composition guard that protects leaf 2's rate window must never raise
  on malformed input — a bad row is excluded, not a reason to abort every other agent's tick.

Full incident history: CLAUDE_HISTORY.md.


**MCX underlying-spot future keys off the FUTURE's own expiry, never the paired option's (2026-10-15)** — `_matched_or_roll()`
([derivatives.py]) no longer rolls the future when the paired option's own expiry has passed; it returns the matched future whenever
its own expiry is still ahead (`inst.x > today_iso`, itself superseded by the next entry). Test:
`backend/tests/test_options_spot.py:test_option_on_its_own_expiry_day_does_not_roll_past_a_still_live_future`.

**MCX virtual-root / underlying-spot future stays current through its own entire expiry day (2026-10-16)** — One helper,
`is_mcx_future_still_current(expiry_iso, now_ist=None)` in [expiry_freeze.py](../../backend/api/algo/expiry_freeze.py), is used by
`symbol_resolver.list_active_futures()` (feeds `background.py:_add_mcx_spot_anchors()`, `resolve_symbol()`, `lookup_mcx_front_month_future()`,
watchlist and symbols MCX lookups), `derivatives._matched_or_roll()` (MCX-only, so NSE/NFO keep their plain compare) and
`derivatives.lookup_mcx_future_for_expiry()`. `_next_nse_future()` (NSE/NFO) is untouched.
(The superseded `inst.x > today_iso` compare is historical; see CLAUDE_HISTORY.md.)
- Tests: `test_root_next_resolver.py`, `test_options_spot.py`, `test_near_month_rollover.py`
  (`test_mcx_on_its_own_expiry_day_stays_on_jun`, `test_derivatives_front_month_on_its_own_expiry_day_stays_on_jun`).
- Invariant: an MCX future is "current" for virtual-root/underlying-spot
purposes through its own entire expiry day and the whole closed overnight window (23:31→08:00
IST); it rolls to the next listed contract only once the next trading day's 08:00 IST open has
passed — never at the bare calendar-date boundary.

**MCX base-metal futures kept in live positions on their real expiry day (2026-10-23; commit `a2f21798`)** —
`is_live_row_past_freeze_window()` ([expiry_freeze.py:425](../../backend/api/algo/expiry_freeze.py#L425)) used the approximate last-Thursday expiry,
which dropped held COPPER, ZINC, LEAD, ALUMINIUM and NICKEL futures from `/api/positions` on their real expiry day.
`_mcx_future_real_expiry()` ([expiry_freeze.py:377](../../backend/api/algo/expiry_freeze.py#L377)) reads the real expiry from the instruments cache
and falls back to the approximation only on a cache miss.
- **Open residual:** `expiry_if_closed_on_own_expiry_day()` (closed-hours sweep) still uses the approximation.
- Invariant: a held MCX future is never dropped from the live fetch on its own expiry day. The real
  expiry date, not a calendar approximation, governs that decision.

**MCX front-month parity in the frontend (2026-10-23; commit `5c56af5a`)** — `findNearestFuture()` ([instruments.js:479](../../frontend/src/lib/data/instruments.js#L479))
and `seedRootMapFromInstruments()` (`frontend/src/lib/data/rootOf.js`) use `isMcxFutureStillCurrent()` ([dateFormat.js:131](../../frontend/src/lib/dateFormat.js#L131))
for MCX rows, matching the backend's weekend-aware rule. NFO and CDS keep the bare-midnight compare.
- **Open residual:** there is no client-side holiday calendar, so a holiday immediately after an MCX expiry is a known gap.
- Invariant: frontend and backend agree on which MCX contract is front-month at every instant,
  except during the holiday residual above.

Full incident history: CLAUDE_HISTORY.md.


**Expiry pre-close alert + auto-close — four exchange-pure agents, final state (2026-10-29; split 2026-11-26; lead times and cooldown 2026-11-22).** Each exchange has one alert and one auto-close: `expiry-day-{mcx,nse}-preclose-alert` (high) and `expiry-day-{mcx,nse}-itm-auto-close` (critical), each `schedule="always"` with one flat boolean leaf. The alert leaf is `is_{mcx,nse}_expiry_preclose_alert_window` (65-min lead) and the close leaf is `..._close_window` (60-min lead), both produced by `_metric_factory_is_expiry_preclose_window_for_exchange(exchange, lead_minutes)` ([metric_is_expiry_preclose_alert_window.py](../../backend/api/algo/grammar_tokens/metric_is_expiry_preclose_alert_window.py)). The window check uses `_is_exchange_expiring_exactly_today()` (`days_to_expiry < 1.0`), which agrees with `ExpiryEngine.scan_positions()`'s `expiry == today` filter. Cooldown is 30 min on all four, so each re-fires inside its window and re-notifies a newly staged leg. The agents are separate per exchange because the agent-level cooldown would otherwise let one exchange's fire silence the other's.
- **Superseded 2026-12-26 (#127, #112).** The four agents named here are retired: they stay in `BUILTIN_AGENTS` but are set inactive at boot while `expiry-close-cycles` is active, so none of them fires or alerts (guard: `backend/tests/test_expiry_112b_old_agent_alerts_retired_2026_12_26.py`). The close is now two cycles of that one agent (alert T-75 / T-30, stage HELD T-70 / T-25, hold 30 / 10 minutes), staged by the one-minute trigger from the resolved close. The lead times (65 / 60), cooldowns (30, 15) and agent names in this entry describe the previous design and apply only after a rollback (single agent deactivated, old four activated). Current rules: "Hard rules" below and `docs/features/expiry-close-cycles.md`.
- **Identification is shared.** The alert render (`_v2_expiry_preclose_alert_section` → `_v2_expiry_exchange_breakdown_or_empty(exchange)`) and the action `_action_live_expiry_auto_close` ([actions_live.py](../../backend/api/algo/actions_live.py)) both call `ExpiryEngine.scan_positions()`. The action narrows by `params.exchange` and keeps only exchanges inside their own window (`_expiry_preclose_exchanges()`, [actions_live.py:1831](../../backend/api/algo/actions_live.py#L1831)). MCX gets 4-rule netting, deepest ITM first with theta as the tie-break; NFO closes ITM/NTM legs unconditionally. Wording lists only positions that need closing ([agent_engine.py:1532-1540](../../backend/api/algo/agent_engine.py#L1532)). A scan failure renders an explicit "position detail unavailable" note, never a blank. For MCX, never say "safe" or "hedged".
- **Double-close guard.** `close_positions()` ([expiry.py](../../backend/api/algo/expiry.py)) skips a leg via `_exp_leg_in_flight_this_session(account, symbol, exchange, side)` when a current-session AlgoOrder for it is HELD, OPEN or CANCEL_FAILED; lookup errors fail toward skipping. Accepted residual: cancelling a HELD row lets it re-stage at the next re-scan (UX only, never a live order).
- **Safety.** Every close lands as HELD via `expiry_close_held()` (`order_hold_gate.py`, `HoldCategory.EXPIRY_CLOSE`, `DEFAULT_HELD=True`) unless `hold.expiry_close_released` is on (`expiry_close_hold_enabled` on `/admin/settings`, `true` = held). Released closes route through `chase_order(..., intent="close")`. The auto-close specs set `trade_mode: "live"` explicitly (see the entry below).
- **Morning previews.** `expiry-day-{mcx,nse}-morning-preview` (high, cooldown 1320) fire once the exchange's session has been open 5 minutes, via `_v2_expiry_morning_preview(context, exchange)` (`is_{mcx,nse}_expiry_morning_preview_window`, [metric_is_expiry_morning_preview_window.py](../../backend/api/algo/grammar_tokens/metric_is_expiry_morning_preview_window.py)), framed "Tentative — priced at today's opening LTP". Two agents, because `_cycle_in_cooldown` gates per agent, not per leaf.
- **Co-located suppression.** The risk alerts and `market-preclose-nonmcx` yield inside the pre-close window (see the risk-alert entry below).
- **Follow-up outside code (obsolete).** The legacy 09:20 `ExpiryEngine.run()` pass no longer runs (its morning loop is removed, see Part C), so `algo.expiry_start_offset_hours` has no effect on the close and the second-HELD-row risk described here is gone; staging is idempotent per exchange + cycle + leg from the order rows.
- Tests: `test_expiry_day_and_preclose_agents.py`, `test_expiry_position_breakdown.py`, `test_expiry_same_window_consolidation.py`, `test_expiry_logic.py`, `test_expiry_close_release_e2e.py`.
- Invariant: a per-exchange pre-close/auto-close agent's own window check must agree with `ExpiryEngine.scan_positions()`'s exact `expiry == today` filter — never a looser lookahead buffer borrowed from a different caller's own, deliberately wider, semantic.
- Invariant (*scope amended 2026-11-12* — holds for the two original agents, not the two risk-alert condition resolvers): alert and auto-close identification can never disagree — they call the identical `ExpiryEngine.scan_positions()`. A root's "unnetted"/"ITM" classification is never duplicated into a second, independent implementation. Full incident history: CLAUDE_HISTORY.md.

**`expiry-day-itm-auto-close` must set `trade_mode: "live"` explicitly (2026-10-31, live incident).** `_ae_build_agent_row()` ([agent_engine.py](../../backend/api/algo/agent_engine.py)) reads `trade_mode` from the spec only when present. Unset, the agent inherited the system default "paper", so a live fire routed 7 closes to the paper engine and bypassed the HELD safety net. Restart-sync does not force-sync `trade_mode`, so existing rows need a one-time DB fix (recorded in history). Tests: `test_builtin_status_sync_preserves_operator_choice.py::TestBuildAgentRowReadsTradeModeFromSpec`, `test_expiry_day_and_preclose_agents.py::TestExpiryDayItmAutoCloseAgents::test_trade_mode_is_live`.
Invariant: a builtin agent spec that explicitly needs `trade_mode: "live"` to reach its own real safety-gate path (hold-by-default, or any other live-only gate) must say so explicitly in its own spec dict — never rely on the system-wide default, which is paper for every new agent. Full history: CLAUDE_HISTORY.md.

**Expiry risk alerts re-based onto the expiry classifier; three expiry-day alerts de-duplicated in the pre-close window (2026-11-12; window retimed 30→65 min on 2026-11-22, and the preclose/auto-close agents it defers to split into four exchange-pure agents on 2026-11-26 — see the entry above).** The MCX risk alert classifies through `classify_from_context()`, which calls `ExpiryEngine.classify_prepared()` ([expiry.py](../../backend/api/algo/expiry.py)) on context data with no broker call, so it is safe on the main loop. `scan_positions()` makes broker calls and is used only by the pre-close alert and the auto-close action. The NFO risk alert uses a `qty != 0` filter plus the generic `is_itm`/`is_future` metrics.

| Caller | Path | Classifier |
|---|---|---|
| `expiry-day-{mcx,nse}-preclose-alert` render helper | `agent_engine.py` `_v2_expiry_preclose_alert_section` → `_v2_expiry_exchange_breakdown_or_empty(exchange)` | `scan_positions()`, via `asyncio.to_thread` |
| `expiry-day-{mcx,nse}-itm-auto-close` action | `actions_live.py` `_action_live_expiry_auto_close` ([actions_live.py:2378](../../backend/api/algo/actions_live.py#L2378)) | `scan_positions()`, via `asyncio.to_thread` ([:1842](../../backend/api/algo/actions_live.py#L1842)) |
| `expiry-mcx-risk-alert` condition | `grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py` ([:129](../../backend/api/algo/grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py#L129)) | `classify_from_context()` ([:172](../../backend/api/algo/grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py#L172)) → `classify_prepared()` |
| `expiry-nfo-risk-alert` condition | `grammar_tokens/scope_positions_expiring_today_nfo.py` ([:52](../../backend/api/algo/grammar_tokens/scope_positions_expiring_today_nfo.py#L52)) | None. A `qty != 0` filter ([:62-66](../../backend/api/algo/grammar_tokens/scope_positions_expiring_today_nfo.py#L62)) plus the generic `is_itm`/`is_future` metrics |

- **Same inputs, not the same data.** `scan_positions()` takes MCX spot from the nearest front-month FUT, while `classify_from_context()` reads per-month `ctx.spot_prices`. The NFO scope window is `≤1.5` days-to-expiry, while `scan_positions()` uses `expiry == today`. Agreement holds by definition, not by a parity test. Empirical coverage: `test_expiry_logic.py::test_scan_positions_and_classify_from_context_agree_on_needs_close`; the guts-netting case is resolver-level only, in `test_scope_positions_expiring_today_mcx_unhedged.py`.
- **Residuals, not fixed.** (1) Futures disagree: the engine never uses an expiring future as a `needs_close` candidate, but `expiry-nfo-risk-alert` still fires on `is_future`, and `expiry-mcx-risk-alert`'s description still says "or is a future". (2) A T-1 leg can be classified by the MCX alert that `scan_positions()` would skip, because the MCX scope does not re-filter by `expiry == today`. (3) Closed by #110: the `is_unhedged`/`net_qty` columns use the same netting (`mcx_netting_columns`).
- **Fail loud.** An exception in the MCX resolver logs CRITICAL and returns every currently-expiring MCX row, so the condition triggers rather than returning a false all-clear ([scope_positions_expiring_today_mcx_unhedged.py:182-207](../../backend/api/algo/grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py#L182)).
- **Same-window consolidation.** *Superseded 2026-12-26: the suppression leaf is now `not{is_{nse,mcx}_expiry_preclose_alert_window == 1}` (the pre-close alert window token, default T-75), not a literal 65; see the "Expiry risk alerts follow the pre-close alert window" hard rule. The text below is the previous shape.* Inside the 65-minute pre-close window (retimed from 30 on 2026-11-22, to match the preclose-alert/auto-close agents' own lead time) the alerts yield to the richer pre-close alert. `market-preclose-nonmcx` ([agent_engine.py:3081](../../backend/api/algo/agent_engine.py#L3081)) is **day-scoped** on `is_nse_expiry_today == 0` ([:3087](../../backend/api/algo/agent_engine.py#L3087)). `expiry-nfo-risk-alert` ([:2683](../../backend/api/algo/agent_engine.py#L2683)) and `expiry-mcx-risk-alert` ([:2699](../../backend/api/algo/agent_engine.py#L2699)) are **window-scoped** on `not{all[is_{exch}_expiry_today == 1, minutes_until_{exch}_close <= 65]}`. `market-preclose-mcx-v2` is deliberately untouched (its own, separate 30-min condition above is unrelated to this suppression window). The one-time migration is `_AE_CONTENT_MATCHED_COND_MIGRATIONS` ([agent_engine_seed_sync.py:231](../../backend/api/algo/agent_engine_seed_sync.py#L231)) via `_ae_apply_content_matched_cond_migration()` ([agent_engine_seed_sync.py:402](../../backend/api/algo/agent_engine_seed_sync.py#L402)), which rewrites only the exact prior shape. Tests: `backend/tests/test_expiry_same_window_consolidation.py`.
- *Known residual.* If an operator deactivates an expiry pre-close alert, the risk alerts and `market-preclose-nonmcx` go silent in that window with no fallback. A fallback would need cross-agent state, which was avoided on purpose.
- Invariant: inside its exchange's pre-close alert window (the setting-backed token, default T-75; 65 minutes before 2026-12-26), an expiry risk alert is quiet unconditionally. The suppression leaf never checks the pre-close alert, so coverage in that window depends on the pre-close alert being active. Outside the window it fires as before. Full history: CLAUDE_HISTORY.md.


## Hard rules (summary, moved from CLAUDE.md 2026-12-26)

- Close-window session source (#110): an `exchange_schedule` date row and a regular day give the window and the close path one close. A day declared only in `market_special_sessions` still moves the window and not the close path (pinned in `test_expiry_110_window_session_source.py`, decision pending), so declare a special session in `exchange_schedule`. A system today-pin row with a close other than the regular one also splits them (close path follows the pin, window does not; the stored MCX default is 23:30 even when the real close is 23:55).
- One MCX netting: `ExpiryEngine.classify_prepared`. Never add a second pass; the `is_unhedged`/`net_qty` columns fill after spot prices and the instruments warm (#110).
- The pre-close alert and the close path run the same stale-frame check (`expiry_frame_flags`), with separate alert episodes so the early alert cannot silence the later one (#110).

Read these before touching this area; the sections below hold the full mechanism and tests.

- *MCX spot resolution*: a transient quote failure changes the price's availability, never which contract anchors it.
- *MCX virtual-root alias no longer flips between calendar-spre*: any virtual root resolves to exactly one active contract token at any given time, for both options-anchored and pure-futures-only roots.
- *Expiry-devolvement daily_book backfill*: a backfilled row carries the account's own EOD stamp. A symbol counts as captured only when the readers would deliver it.
- *Expiry condition gates must resolve the REAL instrument expi*: a condition-gate resolver deciding "is this symbol expiring today" must resolve the SAME real per-contract expiry `ExpiryEngine.scan_positions()` itself filters on — never …
- *Auto-close a short option at a profit target* (#223): a `close_position` fired by a `require_release=True` agent never reaches the broker without first being staged as a HELD row for operator review; auto release is off by default, and no other agent takes the order over.
- *The risk-alert netting prices theta to the real expiry (#110 G15)*: `expiry._opt_from_row` takes the instrument's expiry and uses the symbol parser's guess only on a cold cache. A guess already in the past made theta 0 and lost the `|theta|` tie-break of the netting order. Test: `backend/tests/test_expiry_g15_netting_real_expiry_110.py`.
- *Close-cycle legs are keyed by product (2026-12-31, #110 G14)*: staged, restage, dead-man, stale-row and close-plan status reads use `leg_identity` (account, symbol, side, product). A row or position with no product counts for every product, so an unsure leg is never staged twice.
- *Part C*: an `EXPIRY_CLOSE` hold always gets a real, resolved `auto_release_at` or is refused at stage time — never silently persisted with no deadline. A release's position check accepts a …
- *MCX option-to-future resolution*: every surface displaying an MCX commodity's underlying spot for a HELD position reads the SAME real settlement-anchor contract the Payoff chart's own pricing already uses — never an …
- *MCX option-to-future resolution*: an MCX option's real underlying/devolvement future is resolved by ONE shared function, from real listed instrument data, never from an approximate symbol-derived date and never from a …
- *Positions loss guard*: a critical loss guard never treats a rate-of-change move as noise unless the book is up and has not given back a meaningful amount from its session peak. A grouped alert never shows one …
- *Portfolio-wide divergence guard*: a direction-aware ("toward/away from X") redesign of a rate-of-change alert must reuse a metric that already accounts for time-value/theta decay (the Greeks-model-predicted path), never a …
- *`loss-positions-total`*: this guard never reads market P&L (`day_change_val`/`pnl`/`day_change_percentage`) again. Every leaf's value is a frozen-vol theoretical reprice or a rate of one. A gapped underlying is …
- *MCX virtual-root / underlying-spot future stays current thro*: an MCX future is "current" for virtual-root/underlying-spot purposes through its own entire expiry day and the whole closed overnight window (23:31→08:00 IST); it rolls to the next listed …
- *MCX base-metal futures kept in live positions on their real*: a held MCX future is never dropped from the live fetch on its own expiry day. The real expiry date, not a calendar approximation, governs that decision.
- *MCX front-month parity in the frontend*: frontend and backend agree on which MCX contract is front-month at every instant, except during the holiday residual above.
- *Expiry pre-close alert + auto-close*: a per-exchange pre-close/auto-close agent's own window check must agree with `ExpiryEngine.scan_positions()`'s exact `expiry == today` filter — never a looser lookahead buffer borrowed from …
- *Expiry pre-close alert + auto-close*: alert and auto-close identification can never disagree — they call the identical `ExpiryEngine.scan_positions()`. A root's "unnetted"/"ITM" classification is never duplicated into a second, …
- *`expiry-day-itm-auto-close` must set `trade_mode: "live"` ex*: a builtin agent spec that explicitly needs `trade_mode: "live"` to reach its own real safety-gate path (hold-by-default, or any other live-only gate) must say so explicitly in its own spec …
- *Expiry risk alerts follow the pre-close alert window (2026-12-26)*: an expiry risk alert (`expiry-{nfo,mcx}-risk-alert`) is quiet exactly while its exchange's pre-close alert agent's own condition is true: the suppression leaf is `not{is_{nse,mcx}_expiry_preclose_alert_window == 1}`, the same token the cycle 1 alert starts on (the owning agent's `start` + `alert_lead`, default T-75; the RETIRED setting `expiry.preclose_alert_before_close_min` is read only when no single agent owns the exchange), never a literal minute count. It is exact-expiry-day only, so the evening before expiry the risk alert stays on. Stored stock rows move by `_ae_sync_expiry_30_10_schedule` (`backend/api/algo/agent_engine_seed_sync.py`); an operator-edited condition is left alone. Test: `backend/tests/test_expiry_hold_30_10_schedule_2026_12_26.py`.
- *Deadline-close chase pricing (#111, 2026-12-26)*: an expiry-day close chase (`intent="close"` plus the expiry-only rejection-hold fields; `backend/api/algo/chase_close_pricing.py`) never ends its attempts short of the touch. Its last `expiry.close_marketable_attempts` (default 4) attempts are marketable: the first AT the touch, the rest a bounded step through it (0.25% of the touch per attempt, at most `expiry.close_max_through_pct` = 1% in total). On a one-sided book every attempt prices off the side that exists and walks toward the empty side (at most `expiry.close_one_sided_max_pct` = 5%). Prices are tick-snapped and clamped to the quote's circuit limits when present. An empty book still has no price (intrinsic value is not wired). Every other chase keeps the legacy mid-to-touch price. Test: `backend/tests/test_chase_deadline_close_pricing_2026_12_26.py`.
- *Hard rules from the expiry audit follow-ups (#119, #120, #123, 2026-12-26)*: (#119) the held-close release has a tick fallback, so a release with no live tick for the leg still prices from the last good tick instead of staying HELD for ever; (#120) a close rejected for lack of funds raises its own action-required alert (never a silent retry loop); (#123) a position row with no instrument row is a dropped leg and is logged at CRITICAL once per leg per day (`expiry_dropped_legs`), never skipped quietly. The same silent skip in `_fetch_future_positions` is still open (#123). All three get their first live proof at the 2026-12-29 expiry.
- *Netting can break on a small move (#208)*: a near-the-money or buffer leg nets only against its own mirror contract, so a pair netted at T-25 can need two closes at T-2. From cycle 2's alert time until no chase fits, the one-minute trigger re-runs `classify_prepared` on copies of the legs at spots up to `expiry.netting_break_margin_pct` (default 0.5% of spot, 0 = off) each way and sends one action-required alert per leg set per day with the legs and trigger price (`expiry_netting_watch.py`). Alert only: never stage extra orders from it, widen the NTM exclusion, or write a second netting pass. The urgent terminal alert states the minutes actually left.
- *One expiry close agent (#127, 2026-12-26)*: the two cycles are the two `expiry_close_cycle` calls of the agent `expiry-close-cycles`; every timing number lives in those params (minutes before the resolved close), per exchange (`exchange=ALL|MCX|NFO`, a named exchange wins over ALL, then the lowest agent id). Never add a slug constant: ask `expiry_close_agents` (owner, ids, readiness rows). Never read a cycle timing setting directly: use `expiry_cycles` / `expiry_cycle_offsets` inside `each_exchange(...)`. The six duplicated `expiry.*` cycle settings are RETIRED and read only when no single agent owns the exchange (one release). The old four agents stay in `BUILTIN_AGENTS` and are set inactive at boot while a single agent is active; do not delete them. An invalid cycle spec is rejected on save and, if it reaches the table, runs on the defaults with a critical alert. Every close is staged HELD; `autorelease` (default false, 2026-12-27) only decides whether the hold gets an `auto_release_at`; a manual release runs the same checks as an automatic one, and cycle 2 still supersedes a cycle 1 hold nobody released. A stored call still carrying the old `hold` key is rewritten to `autorelease=false` at boot.
- *Expiry close cycles: trigger, staging rules, stale holds (#110, 2026-12-26)*: the cycles stage from the one-minute trigger in the 30 s expiry watch loop (`backend/api/algo/expiry_cycle_trigger.py`), at instants derived from the RESOLVED close, never from the 5-minute agent tick; the agent action is a second, idempotent caller of the same `run_close_cycles` (serialised by its staging lock, idempotent per exchange + cycle + leg from the order rows). The trigger stages only on prod with the exchange's close agent not inactive, trade mode live, HALT off and no simulator. Rules (`expiry_cycle_rules.py`): a cycle 2 hold releases no later than `expiry.latest_release_before_close_min` (8); cycle 1 is skipped when its chase would run into cycle 2; "too late" means hold + 1 min sweep + chase no longer fit; a cycle 2 leg that ended UNFILLED / REJECTED is staged again with a zero hold (at most 3 times, never after an operator cancel or kill). Cycle windows come from the resolved close with one minute of attribution slack (`expiry_cycles.resolve_cycle_close_utc`). A HELD expiry row carries `intent="close"` and its tier in `detail` (`expiry_close_resume.py`); a shrunk same-sign position cuts the row to the live net, in the first hold (`release_held_order`) and in a repeated-rejection hold (`release_repeated_rejection_hold`, #112 a: filled + live net; a flat, flipped or stale position is still refused); cycle 2 system-cancels a stale cycle 1 HELD row or an unplaced CANCEL_FAILED row (`expiry_stale_hold.py`), never with the operator-cancel mark. Quotes for chase pricing and the release price check come from the market-data broker, account broker as fallback (`chase_quote_source.py`). Tests: `backend/tests/test_expiry_{d1,d2,d3,d4,d5,r6,r8,r9,r10,r13}_*_2026_12_26.py`, `test_expiry_112a_rejection_hold_shrunk_2026_12_26.py`.
- *Intrinsic bound on deadline-close prices (#110 R7, 2026-12-26)*: a deadline close never SELLs below, or BUYs above, intrinsic by more than max(`expiry.close_intrinsic_slack_pct` = 2% of intrinsic, `expiry.close_intrinsic_min_slack_pct` = 0.1% of the underlying); a book missing a side is anchored on intrinsic; intrinsic comes from the option's own resolved underlying (`option_underlying_quote_key`), read in the threaded depth fetch for options expiring today only; with no book and no underlying price the leg alerts instead of waiting silently (`backend/api/algo/chase_intrinsic_bound.py`). This supersedes "An empty book still has no price (intrinsic value is not wired)" in the #111 rule above. The hold release does not stop this (#111): an expiry close whose quote has no bid, no ask and no last price is released when its intrinsic is known (`release_on_intrinsic`), and the HIGH chase then walks from intrinsic to the bound; with no intrinsic it stays HELD and alerts once per symbol per day. A price of zero or one outside the bound is never sent. A MED (cycle 1) chase stays passive and sends nothing on an empty book; cycle 2 covers the leg. Tests: `backend/tests/test_expiry_r7_intrinsic_bound_2026_12_26.py`, `backend/tests/test_expiry_111_empty_book_release_2026_12_26.py`.
- *Expiry checks are never quiet or lost (#110, 2026-12-26)*: the T-10 alert and T+5 report list every leg whose newest row is not FILLED or settled flat, unioned with a fresh scan (`expiry_terminal_legs.py`); a scan failure is retried 3 times then alerts, unknown-moneyness legs always alert (`expiry_scan_retry.py`); the blind-scan guard compares gate and scanned legs by (account, symbol), options only, and flags stale / failed position frames (`expiry_scan_guard.py`, `expiry_frame_flags.py`); the dead-man and readiness checks mark themselves done only after the alert decision, and an empty instrument list is "blind", not "no legs" (`expiry_check_inputs.py`).
- *Expiry close schedule: two cycles, 30 / 10 minute holds (#112, admin 2026-12-26)*: every time is an offset before the RESOLVED close (`backend/api/algo/expiry_cycle_offsets.py`, `expiry_cycles.py`, `expiry_hold_policy.py`; seeds in `backend/shared/helpers/expiry_seeds.py`). Cycle 1: alert T-75, stage HELD T-70, hold `expiry.close_hold_minutes` (30, clamp 0..60), auto-release T-40, MED chase (passive) ends about T-33. Cycle 2: alert T-30, fresh scan and stage HELD T-25, hold `expiry.cycle2_hold_minutes` (10), auto-release T-15, HIGH chase (crosses the book) ends about T-13. T-10 urgent alert and T+5 report unchanged. An operator release at any time starts the chase at once. Rules: exactly one staging per leg per cycle, and one alert per cycle, both from the one-minute trigger (the old auto-close agents' 15 minute cooldown and the old pre-close alert agents' cooldown of 45 matter only after a rollback to those agents; while `expiry-close-cycles` is active they are inactive and send nothing); a cycle 1 hold staged late is cut so hold + chase end before cycle 2's scan (`cycle_release_policy`); `schedule_problems()` (run by the expiry-day readiness check) names a configuration where cycle 1 runs into cycle 2 or cycle 2 does not end before the close; a stored setting still at the previous default follows a changed default at boot (`FOLLOW_DEFAULT_KEYS`), an operator-set value never moves. Tests: `backend/tests/test_expiry_hold_30_10_schedule_2026_12_26.py`, `test_expiry_two_cycles_2026_12_26.py`, `test_expiry_cycle_moves_with_close_2026_12_26.py`.

  | Step | Offset | MCX winter (close 23:55) | MCX US DST (close 23:30) | NFO (close 15:30) |
  |---|---|---|---|---|
  | Cycle 1 alert | T-75 | 22:40 | 22:15 | 14:15 |
  | Cycle 1 stage HELD | T-70 | 22:45 | 22:20 | 14:20 |
  | Dead-man check, cycle 1 | T-65 | 22:50 | 22:25 | 14:25 |
  | Cycle 1 auto-release, MED chase starts | T-40 | 23:15 | 22:50 | 14:50 |
  | Cycle 1 chase ends (worst case) | about T-33 | 23:22 | 22:57 | 14:57 |
  | Cycle 2 alert | T-30 | 23:25 | 23:00 | 15:00 |
  | Cycle 2 fresh scan, stage HELD | T-25 | 23:30 | 23:05 | 15:05 |
  | Dead-man check, cycle 2 | T-20 | 23:35 | 23:10 | 15:10 |
  | Cycle 2 auto-release, HIGH chase starts | T-15 | 23:40 | 23:15 | 15:15 |
  | Cycle 2 chase ends (worst case) | about T-13 | 23:42 | 23:17 | 15:17 |
  | Urgent "legs still open" alert | T-10 | 23:45 | 23:20 | 15:20 |
  | "Legs left open" check (delivered next morning, after market status) | T+5 | 00:00 | 23:35 | 15:35 |

  A special session close (`exchange_schedule` date row) shifts every row by the same amount.
- *The "legs left open" report follows the next market status (2026-12-29, admin)*: the check still runs at T+5, but its telegram / ntfy / email delivery is held until the morning after the close day, for MCX and NFO alike (`backend/api/algo/expiry_report_hold.py`). The check-time log line carries `self_alerted`, so the error agent does not send it. The report is persisted per exchange (`task_markers.expiry_report_held.<EXCHANGE>`); `deliver_due` in the expiry watch loop sends it on the pass after the market status marker covers the due day, else 10 minutes after `market_status_report_start()`, else after the next start (3 minute boot grace for the status catch-up). If persisting fails it is sent at once. Sent before it is marked delivered, so a crash between the two repeats it rather than dropping it. The title names the close day. The T-10 urgent alert and all other alerts stay immediate; no order behaviour changes. Test: `backend/tests/test_expiry_report_morning_hold.py`.
- *One index spot map (#95)*: index spot quote keys come only from `derivatives_symbols._INDEX_LTP_KEY` (`index_spot` / `underlying_ltp_key`). The key is the instrument's tradingsymbol, not its name: MIDCPNIFTY is `NSE:NIFTY MID SELECT`.
- *Warm instruments before an expiry gate (#122)*: the gates are synchronous and never fetch, so async callers (live agent cycle, live close action) call `instruments_warm.warm_instruments_on_miss` first. The wait is bounded (20 s); if the download fails or is slower, that cycle still uses the parser's date.
- *Netting pairs the deep ITM legs first (#124, 2026-12-26)*: `ExpiryEngine._net_commodity_group` walks options, and `_best_opt_partner` picks the partner, by ITM depth DESC (CE `(spot-strike)/strike`, PE `(strike-spot)/strike`, sign of the position ignored), ties on |theta| then |qty| (`backend/api/algo/expiry_net_priority.py`); never |theta| first, which netted near-the-money legs first and left the deep ones to close. Pair validity (4 option rules, 4 futures offsets, devolvement future, NTM exclusion) is unchanged. The Expiry-close tab renders the backend close plan (`GET /api/expiry/close-plan`), so there is no frontend netting copy to keep in step. Test: `backend/tests/test_expiry_net_deep_itm_first_2026_12_26.py`.


**The terminal check scans the close's own day (2026-12-29, #157)** — the post-close window of a late MCX
close starts after midnight. `expiry_terminal_check_once` passes the close's `day` through `prod_scan` and
`_scan_legs` to `ExpiryEngine.scan_positions(expiry_day)`, which also uses it to pick the underlying future.
- Invariant: any step that can run after the close takes its expiry day from the close (or from
  `session_date_of`), never from the calendar date. Callers that only run before the close keep the default.
- Tests: [test_expiry_terminal_close_day_157.py](../../backend/tests/test_expiry_terminal_close_day_157.py).

## Report from the book; no HELD order after the close (#181)

- The "legs left open" report lists a leg only while the broker book holds it and the close-plan netting leaves it to close (quantity capped). Order rows only annotate it. After the close an account whose book was not read is named and none of its legs is listed; the T-10 urgent alert still lists its order rows.
- Cycle 2 cancels every unsent cycle 1 HELD close of the exchange before staging, whether or not the leg is staged again (`supersede_earlier_cycle_holds`).
- No HELD row survives its exchange's close (`expiry_held_sweep.py`, every watch pass): all hold categories, cancelled when a close has passed since staging, or outside session hours when the release gate says closed. Nothing is cleared while the schedule is not loaded. A row with a broker order id (rejection hold) is cleared, by the sweep and by cycle 2, only when the broker says that order is REJECTED, CANCELLED or EXPIRED; otherwise it is kept and listed in the post-close message.
- Per-account read marks of `fetch_positions()` live in `attrs["_per_account_signal"]` of the one concatenated frame: read them through `expiry_frame_flags.account_states`.
- Tests: `backend/tests/test_expiry_held_closed_market_181.py`.

## Exp Close drops closed positions at once (#171)

The grid drops a plan leg as soon as every live position row for its `leg_key` is at zero quantity, and reloads the plan whenever a live quantity changes (`planBookSignature`), besides the 30 s poll. `cache.invalidate("positions")` also drops the cached plan. No matching position row means unknown, never closed. Tests: `exp_close_drops_closed_positions.spec.js`, `expiryClosePlan.test.js`, `test_close_plan_cache_follows_positions_171.py`.

## Exp Close audit (2026-12-30)

Lots come from the position frame (`expiry_close_plan._frame_lots`), a split leg shares its amounts between its rows, expired contracts are not listed (options and futures, from the resolved close; a future with unknown expiry stays listed, #177), and the grid lists only positions the broker book holds open (`planToBandRows` book rows). Full list: [../audits/EXP_CLOSE_AUDIT_2026-12-30.md](../audits/EXP_CLOSE_AUDIT_2026-12-30.md).

- HELD expiry closes follow the live book: each auto-close fire withdraws or cuts those never sent to the broker (`expiry_stale_hold.reconcile_held_closes`), and never on a stale or unreadable position read.

**Unknown listed expiry never hides a row (#173)** — Visibility gates (`is_live_row_past_freeze_window`, and the
`refresh_eligible` answer of `expiry_status`) resolve a cache miss through
[`instruments_warm.listed_expiry()`](../../backend/api/algo/instruments_warm.py), which loads a cold list first (a failed load is not retried for 60 s).
- Invariant: a row is dropped on the symbol-parsed date only when the contract list has rows for that row's exchange
  and the symbol is not among them. No list, or a list missing that exchange (its download failed), keeps the row.
  Tests: `test_unknown_expiry_stays_visible_2026_12_31.py`.
