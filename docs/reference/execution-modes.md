# HALT, owned sessions, mode pill, simulator

Moved verbatim from CLAUDE.md on 2026-12-15 (see CLAUDE.md "Reference index"). Read when working on this area.

**Execution mode resets to LIVE on admin/designated prod login (2026-11-02; commit `c7e66df7`)** —
A prior session's Paper or Shadow toggle does not carry into a new privileged prod login. On `login` for role `admin` or `designated` ([`auth.py:855`](../../backend/api/routes/auth.py#L855)), the handler calls `reset_to_live_mode(reason=f"login by {username}")` ([`execution.py:228`](../../backend/api/routes/execution.py#L228)). Prod-only (`_DEV_MODES`, [`execution.py:47`](../../backend/api/routes/execution.py#L47)); same code as the navbar `live` branch ([`execution.py:174`](../../backend/api/routes/execution.py#L174)).
- Driver stop runs BEFORE the settings writes, because a sim driver's `stop()` calls `_revert_settings()` ([`sim/driver.py`](../../backend/api/algo/sim/driver.py)) and could undo the reset.
- Best-effort: a failure logs a warning and never blocks login. Side effect: it also stops another operator's sim or replay run (cancel source `sim_stop`).
- Invariant: a privileged prod login always lands in LIVE, and the login itself never fails on this reset.
  Full incident history: CLAUDE_HISTORY.md.


**Simulator market-hours guard (default `false` since 2026-10-31)** — `_market_hours_block_check()`
([`routes/simulator.py:187`](../../backend/api/routes/simulator.py#L187)) refuses a sim start (HTTP 409) only when
`simulator.block_during_market_hours` is explicitly enabled on `/admin/settings`. Both read sites
([`routes/simulator.py:220`](../../backend/api/routes/simulator.py#L220), [`:806`](../../backend/api/routes/simulator.py#L806))
fall back to `false`, and `_markets_currently_open()` ([`:240`](../../backend/api/routes/simulator.py#L240)) still masks
exceptions as `False`. Pointers: [`simulator.py:209`](../../backend/api/routes/simulator.py#L209); migration `_flip_sim_block_default_once()`.
Invariant: the sim start gate never blocks by default; the sim engine's own clock, not real exchange hours, is authoritative.
Full incident history: CLAUDE_HISTORY.md.

**Abandoned `mode='sim'` orders get a terminal status when a sim run stops (2026-10-31)** —
`_sd_finalize_stale_open_orders()` ([`sim/driver.py:1230`](../../backend/api/algo/sim/driver.py#L1230)) cancels each
still-open paper order with cancel source `sim_stop` before the stop is recorded (`paper.py` `_CANCEL_SOURCE_LABELS`).
Invariant: stopping a sim run — explicitly, or via a mode-pill switch — never leaves a `mode='sim'`
order dangling at `OPEN`.


## Hard rules (summary, moved from CLAUDE.md 2026-12-26)

Read these before touching this area; the sections below hold the full mechanism and tests.

- *Execution mode resets to LIVE on admin/designated prod login*: a privileged prod login always lands in LIVE, and the login itself never fails on this reset.
- *Simulator market-hours guard (default `false` since 2026-10-*: the sim start gate never blocks by default; the sim engine's own clock, not real exchange hours, is authoritative.
- *Abandoned `mode='sim'` orders get a terminal status when a s*: stopping a sim run — explicitly, or via a mode-pill switch — never leaves a `mode='sim'` order dangling at `OPEN`.
- *Prod is LIVE or HALT; every non-live mode is dev-only (Sprin*: prod never writes an order for a non-live fire. Every surface shows one mode per fire, derived from `_resolve_mode()`. A branch disagreement refuses to boot, never runs in the wrong mode. …
- *Execution-mode audit-2*: HALT is read fresh at every path that can place or resume a broker order, including a sibling retry path that bypasses a higher-level gate (G1, G2) and each row of a fan-out (G4). A sim or …
- *Execution-mode iteration 3*: the designated-only gate is enforced server-side in `set_mode()`. `can_toggle_live_lock` only mirrors it, and the frontend gates on it with `=== true`. A non-designated caller never sees a …
- *Paper-position P&L (#83, 2026-12-26)*: a paper row with no resolved ltp is unmarked (estimated price, `price_estimated` "*", Day P&L 0), never priced at 0; a partly closed paper leg carries its realised P&L from the paper fills. Paper rows only.

## Execution modes — dev/prod split, HALT, owned sessions, backtest analytics (2026-12)

Full behavioural contract: [docs/specs/EXECUTION_MODES_SPEC.md](../../docs/specs/EXECUTION_MODES_SPEC.md).
History: CLAUDE_HISTORY.md "2026-12 — Execution-mode architecture rework". Operator steps:
[ADMIN_GUIDE.md](../../docs/guides/ADMIN_GUIDE.md) "Execution modes — HALT, owned sessions".

**Prod is LIVE or HALT; every non-live mode is dev-only (Sprints 6–8).** `_PROD_MODES = ["live","halt"]`,
`_DEV_MODES = ["idle","paper","shadow","sim","replay"]` ([execution.py:728](../../backend/api/routes/execution.py#L728),
[:740](../../backend/api/routes/execution.py#L740)). `_resolve_mode()` ([actions.py:49](../../backend/api/algo/actions.py#L49))
is the single source of truth. Prod returns `halt` iff `halt_live_trading` or `force_paper`, else `live` iff
`trade_mode == "live"`, else `halt`. Dev returns `paper`/`shadow`. `_resolve_mode()` and the navbar chip do not
read `shadow_mode`/`paper_trading_mode` on prod. The manual-ticket gate `_opp_live_check_mode_gates`
([orders_place.py:1608](../../backend/api/routes/orders_place.py#L1608)) still reads both on prod as a 403 backstop.
- **Mode identity SSOT.** Rich-alert tag (`_agent_execution_mode_tag`, [agent_engine.py:2960](../../backend/api/algo/agent_engine.py#L2960)),
  explicit-alert prefix and audit summary, `AgentEvent.mode` ([models.py:1684](../../backend/api/models.py#L1684),
  migration `_migrate_agent_events_mode`, [database.py:614](../../backend/api/database.py#L614)) and order pills all derive
  from `_resolve_mode()`. Never re-derive a mode in a second place.
- **HALT (S4–S6, OD-9; audit-1/F1/F6/F7).** Flag `execution.halt_live_trading`. Read through
  `settings.get_bool_fresh()` ([settings.py:1170](../../backend/shared/helpers/settings.py#L1170)), never the
  per-process `_CACHE` — `ramboq_api` runs `--workers 1` (OD-7 resolved, audit-1/F2), so this is defense in
  depth for a hypothetical multi-worker future, not evidence of live cross-worker staleness today. Resolved
  once per dispatch entry via `resolve_halt_once()` ([actions.py:1003](../../backend/api/algo/actions.py#L1003)),
  shared between `execute()`'s own dispatch decision and the rich-alert mode tag via a per-entry memo
  (audit-1/F7 — closes a race where the two could independently observe different values across a flag flip).
  Exception for a multi-row `$row` fan-out: row 0 still inherits the entry memo, but rows 1+ each get a fresh
  `{}` memo, so a flag flip mid-fan-out is re-checked per row (audit-2/G4, below).
  Enforced in `execute()`, `_opp_live_check_mode_gates` ([orders_place.py:1605](../../backend/api/routes/orders_place.py#L1605))
  and the basket gate. A halted fire writes one `action_halted` `AgentEvent`, no order and no broker call. Also
  enforced on a HELD order's auto-release and manual release (`release_held_order`/
  `release_repeated_rejection_hold`, [order_release.py:356](../../backend/api/algo/order_release.py#L356) — audit-1/F1;
  the row stays HELD and the auto-release sweep retries it every pass until HALT lifts), on a quantity-increasing
  manual order modify (`_mo_refuse_halt_on_qty_increase`, [orders.py:1004](../../backend/api/routes/orders.py#L1004) —
  audit-1/F6; a decrease or price-only modify is never gated), and on restart-time chase recovery
  (`recover_live_chases()` defers every candidate row into `_HALT_DEFERRED_LIVE_CHASE_ROWS` instead of relaunching
  it, [background.py:9609](../../backend/api/background.py#L9609) — audit-1/F1 Part B, per explicit operator decision;
  a periodic retry sweep, `_recover_halt_deferred_live_chases_once()`, resumes a deferred row automatically once
  HALT lifts). HALT does not stop an ALREADY-RUNNING chase loop (no halt reference inside `chase_order()`'s own
  cancel-and-replace cycle, [chase.py:3713](../../backend/api/algo/chase.py#L3713) — OD-9's accepted boundary; use the
  chase's own Kill path for that). Login never clears it (`reset_to_live_mode`,
  [execution.py:1486](../../backend/api/routes/execution.py#L1486)).
- **Branch detection fails closed (S1, OD-3).** `resolve_deploy_branch()` ([utils.py:143](../../backend/shared/helpers/utils.py#L143))
  cross-checks the committed YAML `deploy_branch` against `RAMBOQ_BRANCH` or the install root (`/opt/ramboq` = main,
  `/opt/ramboq_dev` = dev). On disagreement: CRITICAL `[BRANCH-MISMATCH]`, stderr, and **raise** (refuse to boot).
  Result is cached at import; `is_prod_branch()` ([utils.py:187](../../backend/shared/helpers/utils.py#L187)) reads it.
- **Owned sessions (S14–S15, OD-8; audit-1/F3/F4).** One CAS row `execution.active_session`
  ([execution.py:82](../../backend/api/routes/execution.py#L82)). `acquire_mode_session()`
  ([:491](../../backend/api/routes/execution.py#L491)) runs `_cas_acquire()` under `_SESSION_LOCK`. Conflict raises
  `ModeSessionConflict` ([:136](../../backend/api/routes/execution.py#L136)), mapped to HTTP 409. `force` is admin OR
  designated (`execution._FORCE_ROLES = ("admin", "designated")`, [:91](../../backend/api/routes/execution.py#L91) — widened
  in audit-1/F3 to match what `admin_guard` actually admits). A same-owner re-pick is never a conflict (identical
  mode is a no-op; a mode switch logs and overwrites, `end_reason="same_owner_switch"`). Picking `idle`, or
  picking `sim` while someone else's `replay` is running (or vice versa), now also requires `force` from a
  `_FORCE_ROLES` caller before displacing someone else's session — `ensure_session_release_allowed()`/
  `_ensure_opposite_driver_release_allowed()` ([:781](../../backend/api/routes/execution.py#L781),
  [:827](../../backend/api/routes/execution.py#L827)) — previously these bypassed ownership entirely with no 409.
  `PATCH /api/admin/global-switches`'s `paper_trading_mode` field reuses the same ownership check (it was
  previously an un-gated second writer to this state). `release_mode_session()`
  ([:558](../../backend/api/routes/execution.py#L558)) is an exact-match CAS. `release_stale_sessions_on_boot()`
  ([:656](../../backend/api/routes/execution.py#L656)) clears stale `sim`/`replay` rows (in-memory drivers). The generic
  settings PATCH refuses the five owned keys ([settings.py:37](../../backend/api/routes/settings.py#L37)). A sim/replay
  run's natural end now also resets the stale `dev_active` flag at the driver's own release choke point
  (audit-1/F3/P2-5) — previously the navbar could keep showing PAPER with no owned session after a run ended.
- **Sim/replay refused on prod in code (S7, OD-5).** `SimDriver.assert_enabled()` ([sim/driver.py:144](../../backend/api/algo/sim/driver.py#L144))
  and `ReplayDriver.start()` raise on prod before any cap is read. YAML caps are documentation.
  `deploy.sh` one-shot override ([webhook/deploy.sh:172](../../webhook/deploy.sh#L172)).
- **Session history (S22a/b).** `ModeSession` ([models.py:733](../../backend/api/models.py#L733), `mode_sessions`). Every
  acquire inserts a row; release closes it with an `end_reason`. Replay-a-past-session uses `ModeSession.start_params`.
- **Pulse non-live swap (S23, scope-limited).** `_resolve_auto_swap_mode()` ([positions.py:3961](../../backend/api/routes/positions.py#L3961))
  swaps `GET /api/positions` to the paper or sim synthetic book on dev only. Shadow and replay do not swap. The
  Pulse row builder skips the live-tick overlay under `nonLiveMode` ([pulseUnified.js:416](../../frontend/src/lib/data/pulseUnified.js#L416)).
  The banner is `.mp-nonlive-banner` in `MarketPulse.svelte` ([:4805](../../frontend/src/lib/MarketPulse.svelte#L4805)).
  **Known gap, open:** the swap is in `/api/positions`, so PositionStrip (NavStrip P slot), the derivatives page
  and PerformancePage also receive the synthetic book with NO banner (none reads `non_live_mode`). Firm NAV
  (`nav.py`, `_positions_snapshot()`) is a separate path and is unaffected.
- **Backtest analytics (S26–S30).** All in [mode_session_summary.py](../../backend/api/algo/mode_session_summary.py),
  `compute_session_summary()` ([:804](../../backend/api/algo/mode_session_summary.py#L804)). Win/loss/scratch counts, max
  drawdown ([:448](../../backend/api/algo/mode_session_summary.py#L448)), `equity_curve` downsampled to
  `_EQUITY_CURVE_MAX_POINTS = 300` ([:501](../../backend/api/algo/mode_session_summary.py#L501)) keeping per-bucket min/max.
  `benchmark_curve` is an equal-weight buy-and-hold over involved symbols. Pre-first-tick contributes 0, no
  interpolation, a symbol missing first or last price is excluded, scaled by the sum of first-fill `qty×price`.
  Replay fill participation cap `_REPLAY_MAX_VOLUME_PARTICIPATION = 0.10` ([actions_sim.py:429](../../backend/api/algo/actions_sim.py#L429)).
- **OD outcomes (plan text in `.claude/PLAN.md`).** OD-1 manual non-live tickets on prod rejected
  ([orders_place.py:1983](../../backend/api/routes/orders_place.py#L1983)). OD-2 Test Fire on prod → `halt`. OD-3 refuse to
  boot. OD-4(b) `paper_trading_mode` dev-only, `halt_live_trading` prod-only ([admin.py:1083](../../backend/api/routes/admin.py#L1083)).
  OD-5 deploy.sh one-shot. OD-6 one-shot OPEN-row cancel migration, marker `task_markers.prod_live_only_migration_done`
  ([paper.py:1435](../../backend/api/algo/paper.py#L1435)). **OD-7 resolved (audit-1/F2):** the repo unit
  `webhook/ramboq_api.service` says `--workers 1`, matching deployed reality. Multi-worker stays unsupported
  without further work — no leader election on the background-task scheduler, `chase.py`'s kill-store is an
  in-process dict, circuit-breaker counters are per-process. OD-8 force admin or designated
  (`_FORCE_ROLES`, audit-1/F3). OD-9 HALT covers new broker actions, held-order release, quantity-increasing
  modifies, restart-time chase recovery (deferred while HALT is on, audit-1/F1), and the audit-2/G1–G2
  stuck-OPEN retry and TP-arm paths below; a running chase loop is not stopped.
- Invariant: prod never writes an order for a non-live fire. Every surface shows one mode per fire, derived from
  `_resolve_mode()`. A branch disagreement refuses to boot, never runs in the wrong mode. Sim and replay cannot
  start on prod regardless of any DB flag.
- Tests: `test_execution_mode.py`, `test_halt_live_trading_switch.py`, `test_prod_live_only.py`,
  `test_branch_detection_second_signal.py`, `test_mode_session_ownership.py`, `test_sim_replay_prod_refusal.py`,
  `test_mode_session_summary_sprint27..30.py`, `test_sim_positions_auto_swap_sprint23.py`,
  `test_dev_order_mutation_lockdown.py`, `test_cmd_fire_od2_halt_label.py`, `test_admin_global_switches.py`.
  Full history: CLAUDE_HISTORY.md.

**Execution-mode audit-2 — HALT coverage gaps, sim/replay cross-driver and ownership gates, fan-out
freshness (2026-12; commits `f2db64436`, `76397d7e7`, `8547daf64`, `adf47476a`, `cfbce074f`, `b4966d565`,
`c7b84f54b`)** — Seven fixes from a second read-only audit of the execution-mode system. Each restores one
invariant the audit-1 F-items assumed but did not enforce on every path.
- **G1 — HALT gates `_chase_released()` itself (`f2db64436`).** `_recover_stuck_open_agent_close_rows()`
  ([background.py:7009](../../backend/api/background.py#L7009)) calls `_chase_released()` directly, bypassing the two
  higher-level HALT checks in `release_held_order()` and `release_repeated_rejection_hold()`. The fresh HALT
  read is now `_release_chase_halt_blocks()` ([order_release.py:650](../../backend/api/algo/order_release.py#L650)),
  sitting INSIDE the try/finally around `chase_order()` so the pre-emptive active-chase mark is still released.
  A halt-blocked call returns `"halt_blocked"` ([order_release.py:746](../../backend/api/algo/order_release.py#L746)),
  and `_stuck_open_retry_chase()` ([background.py:6921](../../backend/api/background.py#L6921)) removes the row from
  `_STUCK_OPEN_RETRIED`, so the next sweep retries it once HALT lifts. `_resume_chase_after_hold()` has no own
  check and is out of scope by design ([order_release.py:907](../../backend/api/algo/order_release.py#L907)). The
  same commit also closes an exposure-window gap this fix itself opened (widening the stuck-OPEN deferred
  path from seconds to potentially hours of staleness): `_verify_stuck_open_resume()`
  ([order_release.py:368](../../backend/api/algo/order_release.py#L368)) is a fresh, fail-closed re-check of the
  position before ever reaching `_chase_released()`, called from `_stuck_open_retry_chase()`
  ([background.py:6973](../../backend/api/background.py#L6973)) — note the call site's own in-code comment labels
  this "G2 fix," a sequencing artifact from how the work was reviewed before commit; it is entirely part of
  `f2db64436`/G1, confirmed via `git show --stat`, never touched by G2's own commit. A `"fail"` verdict is
  additionally marked in `_STUCK_OPEN_ALERTED` so the sibling generic "still stuck after retry" alert does not
  also fire a second, redundant alert for the same row.
- **G2 — HALT blocks auto take-profit arming (`76397d7e7`).** `_arm_take_profit()`
  ([orders_place.py:856](../../backend/api/routes/orders_place.py#L856)) checks HALT before any broker work
  (docstring at [orders_place.py:731](../../backend/api/routes/orders_place.py#L731)). A HALT-skipped TP child row
  is persisted with the `[HALT] TP arm deferred` marker ([orders_place.py:616](../../backend/api/routes/orders_place.py#L616)).
  The deferred row is re-dispatched by `_opp_retry_halt_deferred_tp_arms_once()`
  ([orders_place.py:986](../../backend/api/routes/orders_place.py#L986)), hosted in the `_task_order_poll` loop
  ([order_poll.py:330](../../backend/api/algo/order_poll.py#L330)). This commit touches only `orders_place.py`/
  `order_poll.py` (plus tests) — it does not touch `order_release.py`/`background.py` at all.
- **G3 — same-owner sim/replay switch stops the opposite driver (`8547daf64`).** `SimDriver` and
  `ReplayDriver` acquire the session lock directly, bypassing the navbar's `_sm_apply_target()` branch, which
  was the only place that stopped the other driver. `ensure_opposite_driver_stopped()`
  ([execution.py:944](../../backend/api/routes/execution.py#L944)) is now called from both
  `_sd_acquire_session_or_raise()` ([sim/driver.py:1186](../../backend/api/algo/sim/driver.py#L1186)) and
  `_rd_acquire_session_or_raise()` ([replay/driver.py:161](../../backend/api/algo/replay/driver.py#L161)), before
  `acquire_mode_session()`. Stop-then-acquire, never the reverse, so `_cas_acquire()` cannot close the prior
  driver's history row as `same_owner_switch` before its own `stop()` writes its summary. Before this, a
  same-owner `ReplayDriver.start()` over a live sim left both engines running against shared paper tables.
- **G5 — sim/replay stop and step require session ownership (`adf47476a`).** `ensure_session_actor_allowed()`
  ([execution.py:831](../../backend/api/routes/execution.py#L831)) checks the driver's OWN recorded
  `_session_value`, not a fresh read of `execution.active_session`. A fresh read would wrongly 409 a harmless
  no-op stop when an unrelated paper/shadow session holds the lock. Allowed for the recorded owner or a
  `_FORCE_ROLES` caller. Wired into `SimulatorController.stop()` ([simulator.py:507](../../backend/api/routes/simulator.py#L507),
  [:534](../../backend/api/routes/simulator.py#L534)) and `ReplayController.stop()` ([replay.py:132](../../backend/api/routes/replay.py#L132)).
- **G6 — boot-time stale-session cleanup resets `dev_active` (`cfbce074f`).**
  `release_stale_sessions_on_boot()` ([execution.py:1137](../../backend/api/routes/execution.py#L1137)) clears a
  `sim`/`replay` row left by a dead process, but never reset `execution.dev_active`. The F3/P2-5 fix had only
  wired the drivers' own natural-end paths. A genuine release now calls `_restore_dev_active_after_session_end()`
  ([execution.py:1053](../../backend/api/routes/execution.py#L1053)), which re-checks `current_mode_session() is None`
  first, so it cannot clear a flag a new owner has just set.
- **G7 — `SimReplayDriver` enforces the prod lockout and refuses to clobber an active sim (`b4966d565`).**
  `start()` ([replay_driver.py:123](../../backend/api/algo/sim/replay_driver.py#L123)) calls `assert_enabled()` first,
  reusing `SimGuardError` so the route's existing `RuntimeError`→400 mapping is unchanged. It then refuses
  outright, with no force override, when `sim.active` or `sim._run_active` is set, instead of wiping SimDriver's
  display buffers. The `_starting` flag ([replay_driver.py:97](../../backend/api/algo/sim/replay_driver.py#L97)) closes a
  same-driver TOCTOU across the DB `await`. The refusal is synchronous, with no `await` before the buffer wipe.
  Residual, accepted and not fixed: the reverse direction (a SimDriver start while a replay is active) still
  wipes the buffers through SimDriver's own pre-existing logic.
- **G4 — multi-row fan-out gets a fresh HALT read per row (`c7b84f54b`).** `_ae_dispatch_actions()`'s
  `$row` fan-out built `action_ctx = dict(context)` as a SHALLOW copy, so every row shared one
  `_HALT_MEMO_KEY` dict. Row 2's `resolve_halt_once()` reused row 1's possibly stale value. Confirmed
  reproducible: with `get_bool_fresh` sequenced `[False, True, True]`, all three rows dispatched `live`. The
  fix ([agent_engine.py:8126](../../backend/api/algo/agent_engine.py#L8126)) gives rows 1+ a fresh `{}` memo, and
  row 0 keeps the entry memo, since that gap is the same one audit-1/F7 already accepts for the single-execution
  path. The single-execution path is untouched.
  - Residual, accepted: the batch rich alert's mode tag describes the whole entry and is computed once before
    the loop. For a fan-out where the flag flips mid-dispatch, the tag can disagree with a later row's own
    correctly re-checked outcome. Ground truth is each row's own `dispatched`/`action_halted` `AgentEvent`.
  - Cost, deliberate: a prod fan-out of N rows now pays N-1 extra `get_bool_fresh()` settings-table reads
    (a cheap DB read, not a broker call).
- Invariant: HALT is read fresh at every path that can place or resume a broker order, including a sibling
  retry path that bypasses a higher-level gate (G1, G2) and each row of a fan-out (G4). A sim or replay run
  is never displaced or stopped by a caller that does not own it (G3, G5, G7), and a boot-time cleanup never
  leaves `dev_active` set for a session that no longer exists (G6).
  Tests: `test_g1_halt_blocks_chase_released.py`, `test_g2_stuck_open_pre_resume_check.py` (both committed as
  part of G1/`f2db64436`, despite the second file's name — confirmed via `git show --stat`, G2's own commit
  never touches `order_release.py`/`background.py`); `test_g2_halt_blocks_tp_arm.py` (G2); `test_mode_session_ownership.py` (G3 `ensure_opposite_driver_stopped`,
  G6 `test_boot_release_resets_dev_active_when_release_succeeds`,
  `test_stale_sim_row_cleared_on_boot_resets_dev_active_to_false`);
  `test_mode_session_stop_step_ownership.py` (G5); `test_audit2_g4_halt_fanout_staleness.py` (8 tests, incl.
  the `['live','halt','halt']` flip-mid-fan-out proof); `test_sim_replay_driver_g7_guards.py`.
  Full history: CLAUDE_HISTORY.md.

**Execution-mode iteration 3 — LOCK/UNLOCK is designated-only; LOCK label; mode-badge connectivity link; fail-closed prod fallback (2026-12-06)** — Operator decision: only the `designated` role may lock (HALT) or unlock (LIVE) live trading. The navbar path now matches the Settings-page path, which was already `designated`-only. Dev-only targets are unchanged.
- **Backend gate.** `_can_toggle_live_lock(role)` ([execution.py:1434](../../backend/api/routes/execution.py#L1434)) returns `role == "designated"`. `_sm_require_live_lock_role(target, role)` ([execution.py:1447](../../backend/api/routes/execution.py#L1447)) raises HTTP 403, "Only the designated partner can lock or unlock live trading", for `target in ("live", "halt")` when the check fails ([:1454-1458](../../backend/api/routes/execution.py#L1454)). `set_mode()` calls it at [:1838](../../backend/api/routes/execution.py#L1838), before any session-acquire or settings write. Dev-only targets still pass only `admin_guard` (admin and designated). `_FORCE_ROLES` is not used here.
- **`can_toggle_live_lock` on `GET /api/admin/execution/mode`.** `ExecutionModeResponse.can_toggle_live_lock` ([execution.py:1336](../../backend/api/routes/execution.py#L1336)) is set in `get_mode()` ([:1707](../../backend/api/routes/execution.py#L1707)) from the same `_can_toggle_live_lock(role)` call that `set_mode()` enforces. `set_mode()`'s own POST response reads it too ([:1865](../../backend/api/routes/execution.py#L1865)). It is a mirror of the gate, not a second check. `get_mode()` now accepts `request` so it can resolve the role.
- **Frontend gating.** `canToggleLiveLock` ([+layout.svelte:573](<../../frontend/src/routes/(algo)/+layout.svelte#L573>)) is set from `res.can_toggle_live_lock === true` in `loadMode()` ([:758](<../../frontend/src/routes/(algo)/+layout.svelte#L758>)). A missing field therefore fails closed. The standalone LOCK button ([:1402](<../../frontend/src/routes/(algo)/+layout.svelte#L1402>), mobile twin [:1544](<../../frontend/src/routes/(algo)/+layout.svelte#L1544>)) and the prod `live` dropdown entry (`_selectableDropdownModes()`, [:682-684](<../../frontend/src/routes/(algo)/+layout.svelte#L682>)) both require it. Admin and weaker roles see the read-only mode badge only.
- **LOCK label (display only).** `displayModeLabel(mode)` ([:651](<../../frontend/src/routes/(algo)/+layout.svelte#L651>)) returns `LOCK` for `halt` and the uppercased value otherwise. It is used for the badge text ([:1371](<../../frontend/src/routes/(algo)/+layout.svelte#L1371>), [:1528](<../../frontend/src/routes/(algo)/+layout.svelte#L1528>)) and the standalone button text and tooltips. Deliberately unchanged: the `halt_live_trading` flag, the `$executionMode === 'halt'` value, `data-mode="halt"`, the `algo-halt-toggle` class, `MODE_COLOR['halt']`, and every log line and test that says HALT. Do not rename these. The label is the only thing that says LOCK.
- **Mode-badge connectivity link.** `_modeBadgeDegraded` ([:1361](<../../frontend/src/routes/(algo)/+layout.svelte#L1361>), [:1520](<../../frontend/src/routes/(algo)/+layout.svelte#L1520>)) is true only when `brokerChipState()` returns `down` or `partial`, and only when `$connStatus.total > 0`. It adds a `.mode-badge-degraded` class ([CSS :2948](<../../frontend/src/routes/(algo)/+layout.svelte#L2948>)), so only the colour and outline change. The badge text and `data-mode` never change.
  - **`idle` is deliberately excluded from "degraded", though it is not `ok`.** A calendar-confirmed closed ticker (every evening, weekend and holiday) is not a connectivity failure. See the docstring in `brokerHealthState.js`. Counting it would turn the badge amber every night.
  - **Total versus loaded is also not used.** A deliberately disabled spare account reports `loaded: false` by design. A `loaded < total` check would leave the badge permanently amber for an operator with a spare account configured. Per-account health (`down`/`partial`) is the real signal.
- **Fail-closed prod fallback, and a race it closed.** When `allowed_modes` is empty, `loadMode()` ([:768-782](<../../frontend/src/routes/(algo)/+layout.svelte#L768>)) used to fall back to `['live','halt']` on prod. A role that got 403 on `GET /mode` therefore saw a privileged-looking HALT/LIVE UI that would then 403 on click. Prod now falls back to `[]`, which shows no mode UI. Dev keeps `['paper','sim','shadow','replay']`.
  - **Bug found while doing this, fixed.** `_isProdOrUnknownBranch()` ([:668](<../../frontend/src/routes/(algo)/+layout.svelte#L668>)) treats an unresolved `paperStatus.branch` as prod. `pollPaper()` and `loadMode()` fire at mount with no `await` between them. A fast 403 could therefore resolve before `paperStatus`. The old code would then install the dev list. That list is non-empty, so the `length === 0` retry never re-ran and the wrong list stuck for the session. Unknown now fails closed. A slow `paperStatus` only delays the correct answer until the next 30s `loadMode()` poll.
- Invariant: the designated-only gate is enforced server-side in `set_mode()`. `can_toggle_live_lock` only mirrors it, and the frontend gates on it with `=== true`. A non-designated caller never sees a control that would then 403. The LOCK label changes text only, never a value a check reads, and the mode badge's degraded treatment changes its styling only, never its text or value.
- Tests: `backend/tests/test_execution_mode.py` (designated-only `set_mode` 403 and dev-target pass-through, ~L505-705, incl. `test_get_mode_can_toggle_live_lock_field`); `frontend/e2e/execution_mode_lock_gating.spec.js`. The `halt_kill_switch`, `mode_pill_color_consistency` and `shadow_order_placement` specs are also modified in the working tree; their content was not reviewed for this doc entry.
- **2026-12-07 addendum — LIVE/LOCK pill merged into one control.** The navbar no longer renders a separate `.algo-halt-toggle` LOCK button beside the mode badge. One element, `button.algo-mode-badge.mode-trigger`, now owns both the mode display and the prod LIVE↔HALT toggle, on desktop ([+layout.svelte:1426](<../../frontend/src/routes/(algo)/+layout.svelte#L1426>)) and mobile ([:1564](<../../frontend/src/routes/(algo)/+layout.svelte#L1564>)). The pill carries `data-pill-action`, computed in the template from `_isDirectLockToggle()` and `_selectableDropdownModes()`:
  - `toggle`: a designated operator on prod, with the mode `live` or `halt` and the opposite mode in `allowedModes`. A click runs `_onModeTriggerClick()` ([:725](<../../frontend/src/routes/(algo)/+layout.svelte#L725>)), which calls the existing confirm-gated `pickMode()` → `_commitMode()` flow, in both directions. The confirm dialog and the backend gate are unchanged.
  - `menu`: dev's dropdown trigger, unchanged. It opens the list from `_selectableDropdownModes()` ([:696](<../../frontend/src/routes/(algo)/+layout.svelte#L696>)).
  - `none`: fully inert, for a non-designated viewer on prod. The list is empty, so the caret is hidden and the click does nothing. Styled by `.mode-trigger[data-pill-action='none']` ([:2962](<../../frontend/src/routes/(algo)/+layout.svelte#L2962>)).
  - `_selectableDropdownModes()` now excludes `live` and `halt` unconditionally. The prod `live` dropdown entry is gone, because the pill owns that transition.
  - `_isDirectLockToggle()` ([:712](<../../frontend/src/routes/(algo)/+layout.svelte#L712>)) is the one gate, `canToggleLiveLock && mode ∈ {live, halt} && allowedModes.includes(opposite)`. The template and the click handler both read it, so they cannot diverge.
  - Unchanged: the backend designated-only gate (`_sm_require_live_lock_role`, `set_mode()`), the `canToggleLiveLock` source, the LOCK label, `data-mode="halt"`, and the `halt_live_trading` flag.
  - The `algo-halt-toggle` class named in the "LOCK label" bullet above no longer appears in markup. The CSS comment at [+layout.svelte:3003](<../../frontend/src/routes/(algo)/+layout.svelte#L3003>) records the removal, and the e2e specs assert its absence. Don't hunt for it.
  - Tests (the e2e specs were not run for this addendum): `frontend/e2e/mode_pill_color_consistency.spec.js` (markup regex for the `data-pill-action` expression, and no `algo-halt-toggle` markup), `frontend/e2e/halt_kill_switch.spec.js` and `frontend/e2e/execution_mode_lock_gating.spec.js` (`toggle`/`none` assertions).



**Paper-position P&L: realised from the fills, unmarked rows flagged (#83 DRV-26, 2026-12-26)** —
Calls taken on the admin's behalf. [`paper_positions.py`](../../backend/api/algo/paper_positions.py) holds the paper
fill accumulation (moved from `paper.py`, re-exported) and `apply_paper_pnl()`, called by
`positions._build_paper_positions_response`.
- A partly closed paper leg follows the live convention: `average_price` is the open side's average,
  `realised = (sell_avg - buy_avg) x min(buy_qty, sell_qty)`, `pnl = realised + (ltp - average_price) x qty`.
  Before, the row carried a break-even average `abs(net notional) / abs(net qty)` with realised 0, which gave a
  wrong total once realised profit exceeded the remaining cost. A leg never reduced is unchanged.
- A paper row whose ltp is missing or <= 0 after the ticker patch is priced at `prev_close` (else its own average),
  flagged `price_estimated` and `last_price_stale`, with Day P&L 0. Before, it showed `(0 - avg) x qty`.
- Invariant: paper mode only; no live row is read or written by this path.
- Tests: `backend/tests/test_paper_position_pnl_2026_12_26.py`.
