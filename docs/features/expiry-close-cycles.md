# Feature brief: expiry close cycles (MCX and NFO)

Branch `feature/expiry-close-cycles` (cut from `workshop` 2026-12-26). Tracking issue #110, sub-issues #111-#127.
Process: ISSUE_WORKFLOW.md "Major features". This brief is the first commit; every decision below was settled before implementation. Calls taken on the admin's behalf are marked **[call]** and carry `decision-by-claude` + `needs-admin-review` on their issues.

## 1. Goal
Close every in-the-money (and buffer) option position on expiry day, with no failure, in two operator-reviewable cycles before the exchange close. First live proof: GOLDM options expire Tuesday 29 Dec 2026, GOLD options Thursday 31 Dec 2026 (verified on the prod instruments dump of 2026-12-26; they are different days). NFO has the same cycle with no netting.

## 2. Scope
In: one close agent in the agent DSL, two cycles, hold and chase per cycle, per-exchange rules (MCX nets, NFO does not), ITM+buffer, one close plan (SSOT) consumed by the agents, alerts, reports, held staging, devolve backfill and the Expiry-close grid (grid stops netting in the browser), independent monitor (T-10, T+5, dead-man, readiness), all audit findings below.
Out: other exchanges (BFO, CDS), Dhan/Groww postback tokens (operator side, #56 G15), Gemini issues.

## 3. Behaviour (T = resolved market close; every time is an offset, never a clock literal)
| Step | Cycle 1 (medium, passive) | Cycle 2 (high, crosses the book) |
|---|---|---|
| Alert | T-75 | T-30 |
| Place HELD order (fresh scan) | T-70 | T-25 |
| Hold (operator release or cancel) | 30 min | 10 min |
| Auto-release if no action | T-40 | T-15 |
| Chase (independent once released) | 20 x 20 s, ends about T-33 | 10 x 10 s, ends about T-13 |
Then T-10 urgent alert (legs still open), T-0 close, T+5 report, T+15 settlement snapshot, T+30 devolve backfill.

| Event | MCX winter (23:55) | MCX US-DST (23:30) | NFO (15:30) |
|---|---|---|---|
| Cycle 1 alert / place / release | 22:40 / 22:45 / 23:15 | 22:15 / 22:20 / 22:50 | 14:15 / 14:20 / 14:50 |
| Cycle 1 chase ends | 23:22 | 22:57 | 14:57 |
| Cycle 2 alert / place / release | 23:25 / 23:30 / 23:40 | 23:00 / 23:05 / 23:15 | 15:00 / 15:05 / 15:15 |
| Cycle 2 chase ends | 23:42 | 23:17 | 15:17 |
| T-10 / close / T+5 | 23:45 / 23:55 / 00:00 | 23:20 / 23:30 / 23:35 | 15:20 / 15:30 / 15:35 |

Operator rules: release or cancel any time in a hold; a cancel applies to its own cycle only; cycle 2 re-stages a still-open leg; system cancels never count as an operator cancel. Every close is staged HELD; `autorelease=true` releases it by itself after `hold_min`, `autorelease=false` (the setting for both cycles until one expiry has been watched) waits for the operator.

## 4. Design
- **One agent** (DSL, flat params, one call per cycle): `WHEN is_expiry_close_active@funds.total == 1 DO expiry_close_cycle(exchange=ALL, cycle=1, start=70, alert=true, alert_lead=5, autorelease=false, hold_min=30, chase_min=6.7, tier=med), expiry_close_cycle(exchange=ALL, cycle=2, start=25, alert=true, alert_lead=5, autorelease=false, hold_min=10, chase_min=1.7, tier=high)`; agent fields schedule=always, cooldown=0, tier=critical, trade_mode=live. `exchange` = ALL | MCX | NFO. Replaces the four `expiry-day-{mcx,nse}-{preclose-alert,itm-auto-close}` agents (deactivated, not deleted; operator-edited rows kept). Timing lives only in the agent params; duplicate seeded `expiry.*` cycle settings are retired. The buffer, T-10/T+5, readiness and dead-man offsets stay settings.
- **Trigger**: a dedicated 1-minute loop at resolved instants (not the 5-minute performance tick, not the agent cooldown); idempotent per exchange + cycle + leg from order rows; survives restarts.
- **Close plan (SSOT)**: one module builds the plan per exchange: resolved close, ITM+buffer (setting, default 0.5% of strike, per-underlying override), MCX depth-first netting with futures offset rules, NFO no netting. Consumers: agent, alerts/reports, held staging, devolve backfill, risk-alert conditions, grid API. The browser netting (`netMcxGroup`) and the separate alert-condition classifier are removed; a grep guard test fails on a new moneyness/netting copy.
- **Grid**: Expiry-close tab renders the backend plan (pairs, residual to close, reason `ITM`, `ITM+buffer`, `NTM`, `netted`); no frontend netting; spec opens the tab with a mocked plan.
- **Plan API contract (built)**: `GET /api/expiry/close-plan?exchange=ALL|MCX|NFO` (guard `view_all_books`; a trader sees only accounts in scope; 400 on another exchange; cached 10 s). Response: `generated_at`, `exchanges[]` each with `exchange`, `close_utc`, `minutes_to_close`, `status` (`ok` | `degraded` = a position frame was a substitute | `unavailable` = the scan failed, the plan is not known), `note`, `pairs[]` (`pair_id`, `legs` = leg ids, `kind` = `opt_opt` | `opt_fut`) and `legs[]`: `id` (= `leg_key`), `leg_key`, `account` (always masked), `symbol`, `product`, `option_type` (`CE` | `PE` | `FUT`), `strike`, `underlying`, `expiry`, `qty`, `lots` (null when the lot size is not known), `moneyness` (`ITM` | `NTM` | `ITM+buffer` | `ATM` | `OTM` | `UNKNOWN`), `depth_pct` (percent of strike in the money, null when unknown), `pair_id` (null when not netted), `residual_qty` (signed quantity still to close, 0 when none), `needs_close`, `reason` (text), `reason_code` (`ITM` | `ITM+buffer` | `NTM` | `netted` | `UNKNOWN` | `ATM` | `OTM`), `order_status` (status of the newest close-order row of that account and symbol: `HELD`, `OPEN`, `FILLED`, `UNFILLED`, `REJECTED`, `CANCELLED`, `OPERATOR_CANCELLED`, or null) and `order_id`. A future that offsets an option is a leg with `option_type` `FUT`, `qty` = the quantity it offsets, `position_qty` = its whole position, `residual_qty` 0. Every option leg expiring today is listed, also the ones that need nothing.
- **`leg_key`** = `<masked account>|<EXCHANGE>|<TRADINGSYMBOL>|<PRODUCT>`, spelled only in `backend/api/helpers/leg_key.py`. The masked account already carries the per-broker account ordinal (`Z1####`, `Z2####`), so no separate account index is needed. The same key is on every row of `GET /api/positions` (`rows[].leg_key`, set before the account is masked for the viewer), so the grid joins on equality.
- **Reuse** what is built: expiry_cycles, hold policy, close pricing, operator cancel, escalation, T-10/T+5 watch, dead-man, readiness, seeds, literal ratchet.

## 5. Audit findings (Fable audit of `2eabe82d1`..`78e88ad59`) and resolutions
Must-fix:
- **D1 cycle attribution drifts up to 1 min** (expiry_cycles.py:209): derive cycle starts from `resolved_close_utc`, not `now + floored minutes`; 1 minute slack in `cycle_window_utc`; test with non-minute-aligned fires.
- **D2 Dhan close can never release or chase** (quote/depth read the account adapter, Dhan returns `{}`): read quote and depth through `get_market_data_broker()`; placement stays on the account broker.
- **D3 HELD expiry rows lack `intent=close`** so restart recovery and the second rejection hold lose close behaviour: persist intent and tier at staging; recovery and `_resume_chase_after_hold` rebuild the expiry config including rejection-hold fields.
- **D4 T-10/T+5 omit REJECTED legs**: drive both from a fresh plan scan unioned with the order rows; any newest row that is not FILLED or system-resolved flat counts open.
- **D5 a HELD row whose position shrank is stuck and blocks cycle 2**: same-sign smaller net shrinks the row to |net| and releases; a failed price check or CANCEL_FAILED-without-id row is system-cancelled so the next cycle re-stages; cycle 2 supersedes a stale cycle 1 HELD row.
Should-fix:
- **R6 cycle staging depends on cooldown and 5-minute tick**: solved by the 1-minute trigger; cap release no later than about T-8; skip cycle 1 when no room; zero-hold cycle 2 re-stage after a terminal non-fill while time remains; fits-before-close includes hold and sweep latency.
- **R7 no intrinsic bound on deadline prices** **[call]**: SELL never below intrinsic x (1 - `expiry.close_intrinsic_slack_pct`, default 2%), BUY never above intrinsic x (1 + slack); empty or one-sided book anchors on intrinsic from the underlying; assumption: intrinsic from the resolved front future; an unpriced leg alerts instead of aborting silently.
- **R8 failed or partial scan is quiet**: action-required alert for a scan exception and for UNKNOWN moneyness legs; retry the scan up to 3 times inside the fire.
- **R9 blind-scan guard is per exchange**: diff gate legs against scanned legs by (account, symbol); honour stale / fetch_failed / circuit_open frame flags with an alert.
- **R10 checks marked done before the work**: set the done marker after the alert decision; instruments-load failure is not "no legs".
- **R11 no freeze-quantity split or margin preflight**: slice by freeze quantity at staging; run the preflight at T-75 and print the result in the cycle 1 alert.
- **R12 two special-session sources** (#98): one source, `exchange_schedule` override, used by the agent window, hold deadline, dead-man and terminal checks.
- **R13 false blind alert for a lone expiring future**: gate legs restricted to CE/PE.
Drift: mcx-expiry.md rewritten to this brief (stale 65/60/30/3/1 text); frontend theta netting removed by the grid SSOT; hold policy clamps instead of resetting; T-10 title prints actual minutes left; escalation purge keyed on one IST date.

## 6. Test plan
Characterise-first pins for every changed order/chase behaviour; per-finding tests D1-D5, R6-R13; cycle test over 23:30, 23:55, 15:30 and a special-session close with hold true/false and alert true/false; mixed book (MCX pairs + NFO legs) per-exchange staging; restart idempotence; two agents with different timings; grammar/catalog/golden-baseline and frontend corpus tests; clock-literal ratchet; SSOT guard; Playwright spec for the Expiry-close grid; scoped gates per CLAUDE.md (affected pytest, radon, ratchets, svelte-check, related Vitest, text-selected e2e + smoke).

## 7. Rollout and rollback
Merge to `workshop` (--no-ff), dev push + verify (dev never places orders; behaviour proven by tests and a dev dry replay of the alert/plan), prod push + verify, readiness check at the next MCX open. Rollback: old four agents are deactivated, not deleted; reactivating them and deactivating the new agent restores the previous behaviour; settings revert by value. Safety release first: the backend subset already on `workshop` ships by Mon 28 Dec so Tue 29 Dec (GOLDM) is covered; this feature follows.
Operator checks before 29 Dec: both MCX expiry agents active and `trade_mode=live`, `halt_live_trading` off, no simulator on prod, funds for buybacks of short legs.

## 8. Open items
None blocking. Assumptions to review are on the issues with `needs-admin-review`.

## 9. Timing-agent findings and calls (2026-12-26, after commits 2eabe82d1..9868c23f9)
- **One alert per cycle [call]**: today the four agents alert on every fire (T-70/-55/-40/-25/-10) on top of the T-75/T-30 pre-close alerts. The single agent alerts once per cycle (`alert=true`), staging fires are quiet when nothing new is staged.
- **Cooldown 45 is a derived constant [call]**: the single agent has cooldown 0 and fires from the 1-minute trigger at resolved instants, so no alert cooldown can drift when an offset changes; `schedule_problems()` also validates alert lead vs cycle starts.
- **Cycle 2 timing is tight (chase ends ~T-13, urgent alert T-10)**: accepted; release no later than ~T-8 is enforced and a late fire never shortens the hold below the clamp without an alert.
- **Stale classification at release [call]**: release re-checks quantity and side, not moneyness. A leg that went out of the money after staging is still closed (fails toward closing; cost is one cheap order). A leg that turns ITM after T-70 is caught by the cycle 2 fresh scan at T-25.
- **Unknown minutes-to-close**: stages as cycle 1 with the order_hold close clamp as the bound, and sends an action-required alert (R8 family).
- **Hand-added settings row equal to the old default** follows the new default: accepted, documented in the seed-sync docstring.
- **Risk-alert behaviour change**: the evening before expiry the risk alert now stays on (it used to go quiet with no other alert covering); intended.

## 10. Build notes (implementation agent, 2026-12-26)
- **R12 as built**: `expiry_cycle_offsets.resolved_close_utc` / `resolved_open_time` are the one helper (`exchange_schedule` date override, then the regular session) for the hold deadline, cycle trigger, dead-man, terminal check, rejection-hold deadline and readiness window. **Not unified [call]**: the agent window's `minutes_until_*_close` segment flags still read `market_special_sessions` (`fetch_special_sessions`, shared by every agent and guarded against event-loop deadlocks); for the agent-action path the interim rule stays: when its countdown and the resolved close disagree by more than 90 s the countdown wins and it is logged. The one-minute trigger uses the resolved close only. Operator rule until #127: declare a special session in `exchange_schedule`. Since #98 that is the only store: the segment flags read the same date rows.
- **Close plan as built**: `backend/api/algo/expiry_close_plan.py` presents the result of the one classifier (`ExpiryEngine.classify_prepared`, already shared by the agent scan and by `classify_from_context` for the risk-alert scopes); it holds no moneyness or netting rule of its own. The netting pass now records who netted whom (`expiry_net_pairs.note_pair`), which the plan turns into `pairs`. Guard: `test_expiry_close_plan_2026_12_26.py` fails on a second moneyness ladder, netting pass or `leg_key` spelling. **Left as is [call]**: `compute_mcx_ce_pe_net_groups` (CE/PE net quantity per root, used by the `is_unhedged` broadcast in `perf_refresh.py` and the scope token) is a simpler, older net; it is on the guard's shrink-only allow-list and should be replaced by the plan when the single agent (#127) lands. The pre-close alert text, the T-10/T+5 report and the dead-man check still render from the same scan result directly, not through the plan object.
- **Single agent as built (#127)**:
  - *Agent*: `expiry-close-cycles` (`backend/api/algo/expiry_close_agent_spec.py`), seeded active, `trade_mode=live`, schedule always, cooldown 0, tier critical, condition `is_expiry_close_active@funds.total == 1`, two `expiry_close_cycle` calls exactly as in section 4. An existing row's actions are never overwritten at boot, so the operator's edits are the timing.
  - *Tokens*: metric `is_expiry_close_active` (an exchange is open and a held F&O position on it expires today; a wide gate, no timing) and action `expiry_close_cycle` (catalog row in `agent_grammar.yaml`, golden baseline, EBNF doc, frontend corpus line and round-trip test). The frontend grammar is catalog-driven, so `agents.js` needed no change.
  - *Timing source*: `expiry_cycle_config` parses the calls per exchange (a call naming an exchange wins over `ALL`, then the lowest agent id) and the cycle readers (`cycle_starts`, `cycle_tier`, `cycle_hold_minutes`, the pre-close offsets) read the owning agent's numbers inside a per-exchange scope. No agent for an exchange: the old `expiry.*` settings are read. Those six settings (`preclose_alert_before_close_min`, `auto_close_before_close_min`, `cycle2_place_before_close_min`, `cycle2_hold_minutes`, `cycle1_chase_tier`, `cycle2_chase_tier`) stay seeded for one release, marked RETIRED, so a stored value is not pruned and rollback still works; remove them in the release after. `expiry.close_hold_minutes` stays: it is still the hold of a close staged outside a cycle.
  - *Staging*: unchanged engine. The one-minute trigger stages under the owning agent; the agent's own fire runs the same code and is a no-op outside the call's cycle or for an exchange another agent owns. Order rows are read across every expiry close agent, so idempotence is per exchange + cycle + leg whichever agent or path staged the row.
  - *Cooldown 0 [finding]*: the seed stores `cooldown_minutes=0` as designed, but the agent engine reads a zero cooldown as "use the global alert cooldown" (`getattr(agent, 'cooldown_minutes', None) or cfg['cooldown_min']`, 30 minutes by default), so the agent's OWN fire repeats about every 30 minutes, not every tick. The cycles do not depend on it: staging and the cycle alerts come from the one-minute trigger. The engine's zero handling was left as is (it applies to every agent).
  - *Agent fire is silent*: the gate metric is listed as a reminder metric, so a fire of this agent takes the reminder branch, which returns "send nothing" for an agent with cycle calls (no telegram / email / ntfy, no breach log, no agent event, no UI broadcast). Without that listing the fire would send a generic alert each time.
  - *Alert*: `alert=true` sends one alert per exchange and cycle from the trigger, from `alert_lead` minutes before the start (cycle 1 adds the preflight block). The agent fire itself sends no generic alert. The alert is deduplicated in memory per day: a restart inside the alert span can repeat that one alert.
  - *`autorelease` [call]*: `false` stages the HELD row with no `auto_release_at`; the operator's release runs the same live position and price re-checks, then the cycle's chase tier. `true` releases it after `hold_min`.
  - *`chase_min` [call]*: checked against the tier (within one chase interval) on save and at load; it does not change the chase. The tier is the control.
  - *Validation*: on save (HTTP 422 from the agents route) and at boot / every agent reload: an invalid spec raises a critical action-required alert and that agent's exchanges run on the default cycles.
  - *Migration*: the four old agents stay in `BUILTIN_AGENTS` (so they are never pruned) and are set inactive in the boot seed pass while an active single agent exists (`expiry_close_agents.retire_old_agents`); rows, edits and history are kept. Rollback: deactivate `expiry-close-cycles`, activate the old four (they are then left alone at boot), settings are still read.
  - *Slug constants*: gone from the trigger, T-10/T+5 check, dead-man, readiness and the close plan; `expiry_close_agents` is the one registry (guard test). The readiness check asks for the single agent when one exists, else the old alert + auto-close pair.
  - *Not done*: values an operator changed in the six retired settings are not copied into the new agent's params (it seeds with the stock numbers, which equal the setting defaults). The `post_market.py` info log still names the old alert agents. Three older tests of the `mcx_unhedged` scope (`test_positions_underlying_qualifier`, `test_scope_filter_symbol`, `test_scope_where_filter`) fail on this branch from the ITM-buffer change (#117: spot at the strike now reads ITM+buffer), not from this work.
