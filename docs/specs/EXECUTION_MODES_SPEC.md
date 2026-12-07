# Execution Modes — Behavioral Specification

Status: as-built, 2026-12-06. Covers the 31-sprint execution-mode rework (S1–S31, see
[CLAUDE_HISTORY.md](../../CLAUDE_HISTORY.md)). Code pointers were verified by `grep -n` against the
`workshop` tree at this date; line numbers drift, so re-grep before relying on one.

Companion pages: [ADMIN_GUIDE.md](../guides/ADMIN_GUIDE.md) (operator steps),
[CLAUDE.md](../../CLAUDE.md) (engineering entry), [PULSE_SPEC.md](PULSE_SPEC.md) (Pulse grid).

---

## 1. Purpose and the one rule

Prod (`main`) places real orders and nothing else. Dev (any non-`main` branch) is where every
non-live mode (paper, shadow, sim, replay) runs. Every decision about "which mode is this" reads
one resolver, `_resolve_mode()`, and every alert, audit row, order chip and banner derives from the
same value.

---

## 2. Mode taxonomy

| Mode | Branch | Meaning | Writes broker orders? |
|---|---|---|---|
| `live` | prod only | Real order through the broker | Yes |
| `halt` | prod only | Kill switch engaged, or a non-live fire on prod. Logged, never executed | No |
| `idle` | dev only | Engine not running (`execution.dev_active` off) | No |
| `paper` | dev only | Synthetic fill book; real quotes | No (paper engine) |
| `shadow` | dev only | Real quotes plus a broker margin check; no fill or position tracked | Margin check only |
| `sim` | dev only | Scenario-driven simulator run | No |
| `replay` | dev only | Historical candle replay | No |

The lists are fixed by constants, not by convention:

- `_PROD_MODES = ["live", "halt"]` and `_DEV_MODES = ["idle", "paper", "shadow", "sim", "replay"]`
  ([execution.py:728](../../backend/api/routes/execution.py#L728), [:740](../../backend/api/routes/execution.py#L740)).
- The navbar offers only the persistent toggles. `sim` and `replay` are workspaces on
  `/admin/execution`, not navbar chips.

---

## 3. `_resolve_mode()` — the single source of truth

[`_resolve_mode(action_type, agent, context)`](../../backend/api/algo/actions.py#L49) is the only
place an action's execution mode is decided. Precedence, as implemented:

1. `context["sim_mode"]` → `sim`.
2. `context["replay_mode"]` → `replay`.
3. Action not in `BROKER_ACTIONS` → `noop` (no gate applies).
4. **Dev** (`not is_prod_branch()`): `context["force_paper"]` → `paper`; else
   `execution.shadow_mode` → `shadow`; else `paper`.
5. **Prod**: `context["halt_live_trading"]` → `halt`; `context["force_paper"]` → `halt`;
   else `live` if `agent.trade_mode == "live"`, otherwise `halt`.

Prod has exactly two outcomes, `live` and `halt`. `_resolve_mode()` and the navbar chip do not read
`execution.shadow_mode` or `execution.paper_trading_mode` on prod. The manual-ticket gate is the
exception: `_opp_live_check_mode_gates` still reads both on prod, as a defence-in-depth HTTP 403
([orders_place.py:1608-1613](../../backend/api/routes/orders_place.py#L1608)). A leftover `true`
value from before the cutover is neutralised by the one-shot migration (section 7).

Surfaces that derive from this value:

| Surface | Derivation |
|---|---|
| Rich-alert `[PAPER]`/`[SHADOW]`/`[HALT]`/`[SIM]`/`[REPLAY]` tag | `_agent_execution_mode_tag()` ([agent_engine.py:2960](../../backend/api/algo/agent_engine.py#L2960)) |
| Explicit `alert(...)` prefix and audit summary | `execute()` tag map; `dispatch(resolved_mode=)` |
| `AgentEvent.mode` (Alerts-tab filter) | `dispatch()` persists the resolved mode ([models.py](../../backend/api/models.py), `AgentEvent.mode`) |
| Order-display pills | `AlgoOrder.mode` (written by the same resolution path) |
| Navbar chip | `_get_current_mode()` ([execution.py:835](../../backend/api/routes/execution.py#L835)) |

Invariant: a tag, a channel and an audit row for the same fire cannot disagree, because none of
them re-derives the mode.

---

## 4. HALT — prod kill switch

- **Flag.** `execution.halt_live_trading` (bool, `category="execution"`, default `false`). It is
  owned by `/api/admin/execution/mode`; direct PATCH is refused (section 5).
- **Read-through, not cached.** `settings.get_bool_fresh(key, default)`
  ([settings.py:1170](../../backend/shared/helpers/settings.py#L1170)) issues a single-key SELECT.
  `_CACHE` is per-process; `ramboq_api.service` runs `--workers 1` today, the one supported
  configuration (see OD-7 in §13 below), so there is no live cross-worker staleness in practice —
  but this read-through is deliberately safe at any worker count anyway, as defense in depth.
  Safety-critical reads use the fresh read: the agent `execute()` path, the manual ticket gate
  (`_opp_live_check_mode_gates`, [orders_place.py:1605](../../backend/api/routes/orders_place.py#L1605))
  and the basket gate. This read-through's own safety does not extend system-wide: the
  background-task scheduler has no leader election, `chase.py`'s kill-store is an in-process dict,
  and circuit-breaker counters are per-process — multi-worker remains unsupported without further
  work.
- **Display read is cached.** `_get_current_mode()` and `GET /mode` use `get_bool()`
  ([execution.py:891](../../backend/api/routes/execution.py#L891)). Under today's single-worker
  deployment this cache is never actually stale (the one process that writes is the one that reads);
  the cached read is kept as defense in depth for a hypothetical multi-worker future — the
  safety-critical gates above never rely on it.
- **Outcome.** A fire that resolves to `halt` writes no `AlgoOrder`, makes no broker call and does
  not fall through to the paper writer. It writes one `action_halted` `AgentEvent` (visible on the
  Agents events tab and in the Alerts tab under `halt`).
- **Login does not clear HALT.** `reset_to_live_mode()` never writes this key (section 7).
- **Who may lock or unlock (iteration 3, as built).** Only the `designated` role may set the mode to
  `halt` (LOCK) or `live` (UNLOCK) through `POST /api/admin/execution/mode`. Any other role gets HTTP
  403, "Only the designated partner can lock or unlock live trading". The check runs in `set_mode()`
  before any session-acquire or settings write
  ([execution.py:1447](../../backend/api/routes/execution.py#L1447), called at
  [:1838](../../backend/api/routes/execution.py#L1838)). Dev-only targets keep the controller-level
  `admin_guard` (admin and designated) and are unaffected.
- **`can_toggle_live_lock` (iteration 3).** `GET /api/admin/execution/mode` returns this boolean. It
  mirrors the same role check `set_mode()` enforces, so the frontend never shows a LOCK or UNLOCK
  control that would then 403. The navbar's single mode pill
  (`button.algo-mode-badge.mode-trigger`) becomes a one-click LIVE↔LOCK toggle only when it
  is `true` (`data-pill-action="toggle"`, gated by `_isDirectLockToggle()` in
  [+layout.svelte](<../../frontend/src/routes/(algo)/+layout.svelte#L712>)). For other viewers
  the pill is a dev dropdown trigger or fully inert. No separate LOCK button exists.
  A missing field fails closed.
- **Operator label: LOCK.** The operator sees "LOCK" where the mode value is `halt`. The flag
  `execution.halt_live_trading`, the `halt` mode value, `data-mode="halt"` and the CSS class names keep
  their original names. Terms in this document still say HALT, and they refer to the same state.
- **Fail-closed mode controls on prod.** If `GET /mode` is unreachable or returns 403, prod shows no
  mode controls. It never falls back to a guessed `live`/`halt` list. Dev keeps its paper/sim/shadow/
  replay fallback.
- **Scope (OD-9, as built).** HALT gates new agent actions and manual or basket placement. It does
  not stop in-flight chases. `chase.py` contains no reference to `halt_live_trading`; in-flight
  chases keep their own kill path (`kill_chase`, `mark_killed()`).
- **Gated paths (audit-2, as built).** HALT is also read fresh by the stuck-OPEN retry
  (`_chase_released()` itself, [order_release.py:650](../../backend/api/algo/order_release.py#L650);
  a halt-blocked row is retried on a later sweep) and by the deferred take-profit arm retry
  (`_opp_retry_halt_deferred_tp_arms_once()`, [orders_place.py:986](../../backend/api/routes/orders_place.py#L986)).
  Each row of a multi-row `$row` agent fan-out gets its own fresh read after the first row (row 0
  shares the per-entry read used by the rich alert). The batch alert's mode tag is computed once for
  the whole entry, so it can disagree with a later row's own outcome; each row's `AgentEvent` is the
  ground truth.

---

## 5. Branch detection (fail-closed)

[`utils.py`](../../backend/shared/helpers/utils.py#L88) resolves the branch from two independent
signals and refuses to boot on a confirmed disagreement.

- **Signal 1, committed YAML:** `deploy_branch` in
  [backend_config.yaml](../../backend/config/backend_config.yaml).
- **Signal 2, env then install path:** `RAMBOQ_BRANCH` if set
  ([`_branch_from_env`](../../backend/shared/helpers/utils.py#L110)), else the install root
  ([`_branch_from_install_path`](../../backend/shared/helpers/utils.py#L88): `/opt/ramboq_dev` →
  `dev`, `/opt/ramboq` → `main`, anything else → no signal).
- **Combination.** `_compute_deploy_branch()` ([utils.py:121](../../backend/shared/helpers/utils.py#L121))
  is pure. No signal → YAML verbatim (local dev, tests, CI). Agreeing signal → YAML verbatim, so a
  non-`main` name such as `workshop` is preserved. Disagreement on prod-ness → mismatch.
- **Outcome on mismatch (OD-3, as built: refuse to boot).** `resolve_deploy_branch()`
  ([utils.py:143](../../backend/shared/helpers/utils.py#L143)) logs CRITICAL `[BRANCH-MISMATCH]`,
  writes the same line to stderr and raises `RuntimeError`. It does not fall back to dev and keep
  running. The result is computed once at import; `is_prod_branch()` reads the cached value.

Note: the plan text (D4) proposed "resolve dev and log CRITICAL". The shipped behaviour is the
OD-3 "refuse to boot" option. The consequence is a loud restart loop rather than a silently
degraded host.

---

## 6. Session ownership (dev only)

Non-live sessions on dev are owned. Only one paper, shadow, sim or replay session runs at a time.

- **Storage.** One `settings` row, `execution.active_session`
  ([execution.py:82](../../backend/api/routes/execution.py#L82)). Value is JSON
  `{mode, owner, owner_role, started_at, boot_id, history_id}`, or `""` when free.
- **Acquire.** `acquire_mode_session(user, role, mode, *, force=False, params=None)`
  ([execution.py:491](../../backend/api/routes/execution.py#L491)). It runs under the module-level
  `_SESSION_LOCK`, then a compare-and-set `UPDATE ... WHERE value = ''` in `_cas_acquire()`
  ([:196](../../backend/api/routes/execution.py#L196)). Zero rows updated means the session is held.
  A select-then-update is not race-safe, which is why the CAS is required.
- **409.** On conflict the route raises HTTP 409 with the owner, mode and start time
  (`ModeSessionConflict`, [execution.py:136](../../backend/api/routes/execution.py#L136)). The
  simulator, replay and execution-mode routes all map it.
- **Force takeover (OD-8, as built: admin only).** `force=true` takes over only when
  `role == "admin"`. A non-admin `force` still returns 409. A takeover logs a WARNING naming both the
  new and the displaced owner.
- **Release.** `release_mode_session()` ([execution.py:558](../../backend/api/routes/execution.py#L558))
  is an exact-match CAS on the raw value the caller acquired. It never clears a session that
  replaced the caller's own. It never raises.
- **Boot recovery.** `release_stale_sessions_on_boot()`
  ([execution.py:1137](../../backend/api/routes/execution.py#L1137)) clears a `sim`/`replay` row whose
  `boot_id` differs from this process, because both drivers are in-memory. `paper`/`shadow` rows
  survive a restart and their history id is rehydrated. A genuine boot-time release also resets
  `execution.dev_active`, only if no new session has acquired the lock in the meantime.
- **Ownership on stop and step (audit-2).** `ensure_session_actor_allowed()`
  ([execution.py:831](../../backend/api/routes/execution.py#L831)) gates `SimDriver` and `ReplayDriver`
  stop and step against the driver's own recorded session value, not the shared row. The recorded owner
  or a `_FORCE_ROLES` caller may act. A driver with no recorded session is a no-op.
- **Cross-driver switch (audit-2).** A `SimDriver` or `ReplayDriver` start first calls
  `ensure_opposite_driver_stopped()` ([execution.py:944](../../backend/api/routes/execution.py#L944)),
  so the opposite driver is stopped before the session lock is acquired, never after.
- **Settings denylist.** `PATCH /api/admin/settings/{key}` refuses `execution.active_session`,
  `execution.paper_trading_mode`, `execution.shadow_mode`, `execution.halt_live_trading` and
  `execution.dev_active` with HTTP 400, "owned by /api/admin/execution/mode"
  ([settings.py:37](../../backend/api/routes/settings.py#L37), [:46](../../backend/api/routes/settings.py#L46)).
  A generic editor must not be a second writer that defeats ownership.

Prod has no owned non-live session because prod has no non-live mode (section 8).

---

## 7. Prod live-only cutover and login reset

- **Login reset.** On admin or designated login, `reset_to_live_mode()`
  ([execution.py:1486](../../backend/api/routes/execution.py#L1486)) stops the drivers and clears the
  legacy `paper_trading_mode` and `shadow_mode` values. Per plan (D2), it never touches
  `halt_live_trading`. This is pinned by
  `backend/tests/test_auth_login_reset_to_live.py::test_admin_login_on_prod_leaves_halt_live_trading_untouched`
  ([test_auth_login_reset_to_live.py:195](../../backend/tests/test_auth_login_reset_to_live.py#L195)).
- **One-shot prod migration (OD-6, as built).** `run_prod_live_only_migration()`
  ([paper.py:1435](../../backend/api/algo/paper.py#L1435)) is guarded by
  `task_markers.prod_live_only_migration_done`. It cancels OPEN non-live `AlgoOrder` rows with
  `source="prod_live_only_migration"` and forces `halt_live_trading=true` if a legacy flag was still
  set. It is a no-op on dev.
- **Manual non-live tickets on prod (OD-1, as built: rejected).**
  `_ticket_reject_non_live_on_prod()` ([orders_place.py:1983](../../backend/api/routes/orders_place.py#L1983))
  refuses any non-`live` ticket mode on prod before any persistence. The basket path follows the same
  rule in `_bk_resolve_effective_mode()` ([orders_basket.py:258](../../backend/api/routes/orders_basket.py#L258)).

---

## 8. Sim and replay on prod (refused in code)

`SimDriver.assert_enabled()` ([sim/driver.py:144](../../backend/api/algo/sim/driver.py#L144)) and
`ReplayDriver.start()` raise when `is_prod_branch()`, before any capability flag is read. The YAML
caps are documentation only: `cap_in_prod.simulator` and `cap_in_prod.replay` are `False`, and the
dead `cap_in_prod.shadow` key is removed ([backend_config.yaml:44-54](../../backend/config/backend_config.yaml#L44)).
`webhook/deploy.sh` applies a one-shot forced override of those two keys, because its config merge
would otherwise carry a server's stale `True` forward (OD-5, [deploy.sh:172-190](../../webhook/deploy.sh#L172)).

Capability flags are DB-overridable (`notifications.<cap>_enabled`), so the code refusal is the
control, not the YAML.

---

## 9. Sim and replay driver behaviour

- **Sim crash and auto-complete.** Both the crash handler and `_check_auto_complete()`
  ([sim/driver.py:3023](../../backend/api/algo/sim/driver.py#L3023)) run `_finalize_iteration()`
  ([:1498](../../backend/api/algo/sim/driver.py#L1498)). Finalization reverts sim-mutated settings,
  cancels OPEN `mode='sim'` rows with cancel source `sim_stop`, flushes the recording and kicks the
  performance poller. Before this, a crash left the settings mutated and the OPEN rows dangling.
- **Replay.** `context["now"]` is an aware IST `datetime`. `broadcast_fn` tolerates extra kwargs.
  `on_fire` is threaded through the context, so `/api/replay/results` is populated. `stop()`
  cancels OPEN replay paper rows with `replay_stop`.
- **Replay alerts are log-only (per plan S9; `replay_mode` parameter confirmed on
  `events.dispatch`, [events.py:596](../../backend/api/algo/events.py#L596)).** The routing that
  suppresses external channels was not re-read line by line in this pass.
- **Replay log-feed isolation (per plan S10; the `ramboq:logfeed:hw` key and the `run_cycle`
  guard are from the plan text, not re-verified in this pass).**
- **Paper ledger isolation (verified).** `_schedule_ledger_write` returns early for labels
  `sim`, `paper`, `replay` and `shadow` ([paper.py:761](../../backend/api/algo/paper.py#L761)).
  Per the code comment there, no `label="live"` engine exists, so live fills are unaffected.
- **Replay fill realism (S26).** Replay fill prices come from the replay quote source, not the
  requested price. A single fill larger than `_REPLAY_MAX_VOLUME_PARTICIPATION = 0.10` (10%) of the
  current candle's volume is rejected
  ([actions_sim.py:429](../../backend/api/algo/actions_sim.py#L429)). This is a bounded participation
  heuristic, not an order-book or market-impact model. Note: the S26 commit could not be read from a
  commit body in this pass; the constant and the function docstring above are the evidence.

---

## 10. Pulse non-live data swap (S23)

When a paper or sim session is active on dev, `GET /api/positions` with no explicit `?mode=` returns
that engine's synthetic book instead of the broker book.

- **Gate.** `_resolve_auto_swap_mode()` ([positions.py:3961](../../backend/api/routes/positions.py#L3961))
  returns `None` on prod before reading any session. It returns `paper` or `sim` only. `shadow` and
  `replay` resolve to `None` because they have no synthetic book.
- **Response marker.** The swapped response carries `non_live_mode` (`"paper"` or `"sim"`).
  An explicit `?mode=paper` response sets `non_live_mode="paper"` too, since every row in it is
  synthetic ([positions.py](../../backend/api/routes/positions.py), paper-only fast path). An explicit
  `?mode=both` response never sets it, because it mixes live and paper rows.
- **Frontend, Pulse only.** `MarketPulse.svelte` reads `non_live_mode` from the Pulse positions
  store meta (`positionsNonLiveMode`, [MarketPulse.svelte:209](../../frontend/src/lib/MarketPulse.svelte#L209)).
  The Pulse row builder skips the live-tick overlay and stamps `row._nonLiveMode`
  ([pulseUnified.js:416-594](../../frontend/src/lib/data/pulseUnified.js#L416)). The banner is
  `.mp-nonlive-banner` in `MarketPulse.svelte` (`data-testid="pulse-non-live-banner"`,
  [MarketPulse.svelte:4805](../../frontend/src/lib/MarketPulse.svelte#L4805)). It is not the S15
  `SessionOwnershipBanner.svelte`, which shows session ownership only.

**Known scope gap: other surfaces show the synthetic book with no banner (open, not fixed).**

- The swap happens in the backend `/api/positions` route, so every consumer of that route receives
  the paper or sim book while a session runs on dev.
- Grep, 2026-12-06: `PositionStrip.svelte` (via the navbar `portfolioStore`), the derivatives page
  (its own comment says the navbar PositionStrip sums rows from `/api/positions`) and
  `PerformancePage.svelte` consume that response. None of them references `non_live_mode` or
  `nonLiveMode`, so none shows the banner. The shared store only uses `non_live_mode` to skip its
  Tier-2 cache write (`marketDataStores.svelte.js:114`).
- NavStrip's P slot is documented in CLAUDE.md (Day P&L section) as reading `portfolioStore`, which
  is the same family of store. Not traced line by line in this pass. The firm-NAV figure is a
  separate backend path (`nav.py` via `_positions_snapshot()`, pinned unchanged by the S23 test).
- Consequence: an operator viewing PositionStrip, the derivatives page or Performance during a dev
  paper or sim session sees simulated positions and P&L with no indicator. Only the Pulse grid
  shows the banner.
- Shadow and replay sessions do not swap at all (`_resolve_auto_swap_mode` returns `None` for them).

---

## 11. Session history (S22a, S22b)

- **Table.** `ModeSession` ([models.py:733](../../backend/api/models.py#L733), `mode_sessions`).
  Every paper, shadow, sim and replay acquire inserts a row. Release, displacement, stale-boot cleanup
  and patch-race loss close it with an `end_reason` (for example `released`, `force_takeover`,
  `stale_boot_cleanup`, `patch_race_lost`).
- **Summary.** The end-of-run P&L summary is stamped on close (S27 onward), from
  `backend/api/algo/mode_session_summary.py`.
- **Replay a past session (S22b).** The acquire-time `params` (the driver's start kwargs) are
  stored in `ModeSession.start_params`. A past sim or replay session can be re-run from its stored
  parameters. Paper and shadow store no params and are not replayable.
- **List.** `ModeSessionInfo` and `ModeSessionListResponse` ([execution.py:743](../../backend/api/routes/execution.py#L743),
  [:778](../../backend/api/routes/execution.py#L778)) back the Sessions list (`SessionsList.svelte`).

---

## 12. Backtesting analytics (S27–S30)

All computed in [`mode_session_summary.py`](../../backend/api/algo/mode_session_summary.py) by
`compute_session_summary()` ([:804](../../backend/api/algo/mode_session_summary.py#L804)). Sim and
replay share this one function, so the two modes cannot report different metrics for the same
definition.

- **P&L and fees (S27).** `_session_fees()` ([:236](../../backend/api/algo/mode_session_summary.py#L236)),
  `_gross_pnl_from_positions()` ([:298](../../backend/api/algo/mode_session_summary.py#L298)) and
  `_gross_pnl_from_fill_rows()` ([:349](../../backend/api/algo/mode_session_summary.py#L349)). Both
  fill and position paths read the same `AlgoOrder(mode=..., status='FILLED')` rows through
  `_fetch_filled_algo_orders()` ([:307](../../backend/api/algo/mode_session_summary.py#L307)).
- **Win, loss and scratch (S28).** Among flat symbols, classified per fill row. Returned as
  `win_count`, `loss_count`, `scratch_count`.
- **Max drawdown (S28).** `_compute_max_drawdown()` ([:448](../../backend/api/algo/mode_session_summary.py#L448)).
- **Equity curve (S29).** The persisted `pnl_history` is downsampled by `_downsample_pnl_history()`
  ([:545](../../backend/api/algo/mode_session_summary.py#L545)) to at most
  `_EQUITY_CURVE_MAX_POINTS = 300` ([:501](../../backend/api/algo/mode_session_summary.py#L501)). Each
  bucket keeps its own min and max, so the global min and max survive downsampling. Points are
  `[tick_index, value]` pairs.
- **Buy-and-hold benchmark (S30).** Returned as `benchmark_curve`, same shape and downsampling as
  `equity_curve`.
  - *Involved symbols:* those with at least one valid FILLED row in this run
    (`_benchmark_symbol_fills()`, [:613](../../backend/api/algo/mode_session_summary.py#L613)).
  - *Weighting:* **equal weight per involved symbol**, a plain unweighted mean of per-symbol
    returns at each tick. Not notional- or volume-weighted. The included set is fixed up front.
  - *Before a symbol's first tick* it contributes 0. *After its first tick* it contributes
    `forward_filled_price / first_price - 1`. After its last observation the last price is held
    flat. Prices are never interpolated.
  - *Exclusion:* a symbol whose first or last captured price is missing, zero or unavailable is
    dropped entirely, never averaged in at a fabricated price.
  - *Scaling:* the composite return is multiplied by `C`, the sum over included symbols of
    `qty × price` of each symbol's earliest fill. This is a single uniform scalar, so it does not
    change the equal weighting.
  - *Tick alignment:* evaluated on the exact tick indices of `pnl_history`
    (`_build_benchmark_return_series()`, [:665](../../backend/api/algo/mode_session_summary.py#L665);
    `_compute_benchmark_curve()`, [:742](../../backend/api/algo/mode_session_summary.py#L742)).
  - *Degrade:* no involved symbols, no price history or no tick overlap returns `benchmark_curve: []`.
    It never raises.
  - *Price sources:* `SimDriver._sd_benchmark_price_series()` ([sim/driver.py:3366](../../backend/api/algo/sim/driver.py#L3366))
    and `ReplayDriver._rd_benchmark_price_series()` ([replay/driver.py:664](../../backend/api/algo/replay/driver.py#L664)).
    Each reuses prices the driver already captured for charting. No second historical fetch.

---

## 13. Operator decisions — final outcomes

The plan text (`.claude/PLAN.md`, "Operator decisions required") listed OD-1 to OD-9 with a
recommendation for each. The table records what the code does now. "Verified" means a grep of the
code or tests confirmed the behaviour in this pass.

| ID | Question | Outcome as built | Evidence |
|---|---|---|---|
| OD-1 | Manual `mode='paper'` tickets on prod | **Rejected** (403), before persistence | `_ticket_reject_non_live_on_prod()` [orders_place.py:1983](../../backend/api/routes/orders_place.py#L1983); verified |
| OD-2 | Test Fire / `agent fire` on prod (`force_paper`) | Resolves to `halt`; CLI output reports the halt, not a paper fire | `_resolve_mode` [actions.py:155](../../backend/api/algo/actions.py#L155); `agents.py` `_cmd_fire` OD-2 text; verified |
| OD-3 | Branch mismatch: run as dev or refuse to boot | **Refuse to boot** (`RuntimeError`) | `resolve_deploy_branch()` [utils.py:143](../../backend/shared/helpers/utils.py#L143); verified |
| OD-4 | Global-switches `paper_trading_mode` | **(b)**: `paper_trading_mode` dev-only, new `halt_live_trading` prod-only, each refused on the wrong branch | [admin.py:1083](../../backend/api/routes/admin.py#L1083), [:1195](../../backend/api/routes/admin.py#L1195); tests `test_admin_global_switches.py`; verified |
| OD-5 | deploy.sh one-shot override of sim/replay caps | **Implemented** one-shot override; `cap_in_prod.shadow` removed | [deploy.sh:172-190](../../webhook/deploy.sh#L172), [backend_config.yaml:44-54](../../backend/config/backend_config.yaml#L44); verified |
| OD-6 | Stray non-live OPEN rows on prod | **Implemented** one-shot cancel, marker-guarded | [paper.py:1435](../../backend/api/algo/paper.py#L1435) (`prod_live_only_migration_done`); verified |
| OD-7 | `ramboq_api.service` `--workers 2` vs memory `--workers 1` | **Resolved.** Repo unit now says `--workers 1`, matching deployed reality. D1's read-through is correct at any worker count, but the background-task scheduler (no leader election), `chase.py`'s kill-store (in-process dict) and the circuit-breaker counters (per-process) are NOT — multi-worker remains unsupported without further work | [webhook/ramboq_api.service:14](../../webhook/ramboq_api.service#L14); verified (unit text) |
| OD-8 | Force takeover: admin only or admin plus designated | **Admin or designated** (`_FORCE_ROLES`, widened audit-1/F3 to match what `admin_guard` admits) | [execution.py:91](../../backend/api/routes/execution.py#L91); verified |
| OD-9 | HALT scope: new actions only or also kill open chases | **New broker actions, held-order release, quantity-increasing manual modifies (audit-1/F1, F6), and restart-time live-chase recovery.** `recover_live_chases()` defers an OPEN live chase while HALT is on and retries it on a 30s sweep once HALT lifts (audit-1/F1 Part B, [background.py:9611](../../backend/api/background.py#L9611)). An already-running chase's loop is not stopped by HALT (no halt reference in `chase.py`) | No halt reference in `chase.py`'s live loop; verified by absence |

Items marked "verified" were confirmed in source.

---

## 14. Invariants

1. Prod has exactly two modes, `live` and `halt`, and a non-live fire on prod never writes an order.
2. The kill switch is read from the database on every live-bound decision, never from the process cache.
3. A branch disagreement refuses to boot; it never silently runs in the wrong mode.
4. At most one non-live session runs on dev. Acquire is CAS-guarded, and a 409 names the owner.
5. A generic settings write cannot change an owned execution key.
6. Every alert, audit row and order chip for one fire shows the same mode, from `_resolve_mode()`.
7. Sim and replay cannot start on prod regardless of any flag.
8. A synthetic (non-live) book is never shown on prod, and always carries a marker where the swap
   applies. The unswapped surfaces listed in section 10 are a known gap.
