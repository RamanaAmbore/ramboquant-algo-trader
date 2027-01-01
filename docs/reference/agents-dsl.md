# Agent DSL, preamble, hedge_pct

Moved verbatim from CLAUDE.md on 2026-12-15 (see CLAUDE.md "Reference index"). Read when working on this area.

**Agent action-dispatch SSOT (2026-10-08; `help` added 2026-10-23)** —
`_LIVE_ACTION_HANDLERS`/`_NOOP_ACTION_HANDLERS` in `backend/api/algo/actions.py` are the sole action-dispatch tables.
Real broker actions go through `_dispatch_live_action()` to `_action_live_*` in `actions_live.py`; non-broker noops
(`monitor_order`/`deactivate_agent`/`set_flag`/`log`/`help`/`send_summary`/`send_market_status`) go through `_al_run_noop_handler()`.
Dispatch-table resolver names need not match the DSL token (`log` → `emit_log`, `help` → `help_lookup`).
`GrammarRegistry`'s `actions` table (`grammar_registry.py`) is catalog metadata only and is never live-dispatched.
The 7 dead grammar-resolver stubs were removed; their `agent_grammar.yaml` `resolver:` lines are explicit `null` (not deleted), so `seed_grammar_tokens()` overwrites stale DB resolver strings.
Full history: CLAUDE_HISTORY.md.

**`log` token (renamed from `emit_log`), `priority` param, `help` action, structural DEBUG exemption (2026-10-23)** —
- `log(level=..., priority=..., message=...)` is the DSL token; `priority` is threaded into the log `extra` only when set, and `_rec_tracked_ntfy_priority()` ([event_agents.py](../../backend/api/algo/event_agents.py)) honours an explicit `rec["extra"]["priority"]` first. `debug(x)` never sets priority.
- `help` action (resolver `help_lookup`) is read-only catalog introspection via `GrammarRegistry.find_tokens(name)`; it is logged at DEBUG with no alert tags.
- Structural DEBUG exemption: `event_agents.py:_dispatch_agent`'s loop drops any `level == "DEBUG"` record before conditions are evaluated, for every `kind='event'` agent. Test: `backend/tests/test_help_lookup_action.py::TestDebugExemption`.
- Golden baseline `backend/tests/golden/agent_grammar_baseline.json` is kept in lockstep with the YAML (`test_system_tokens_byte_for_byte_equal_to_baseline`).
- Open follow-up: stale fixtures still name `emit_log` in `frontend/src/lib/__tests__/consoleDispatch.test.js` and `agentsDecompiler.test.js`, plus comments in `LogPanel.svelte` (~L355) and `backend/api/algo/events.py` (~L188).
  Pointers: [actions.py](../../backend/api/algo/actions.py), [grammar_registry.py](../../backend/api/algo/grammar_registry.py), [event_agents.py:_dispatch_agent](../../backend/api/algo/event_agents.py), [agents.js](../../frontend/src/lib/command/grammars/agents.js). Tests: `backend/tests/test_help_lookup_action.py::TestDebugExemption`, `backend/tests/golden/agent_grammar_baseline.json` (`test_system_tokens_byte_for_byte_equal_to_baseline`).
  Full history: CLAUDE_HISTORY.md.

**Unified agent DSL — one statement vocabulary, `WHEN…DO…` is the only conditional wrapper (2026-10-23)** —
The Console grammar ([agents.js](../../frontend/src/lib/command/grammars/agents.js)) shares one statement vocabulary (`order`, `bracket`, `alert`, `log`, `debug`, `help`, and any action call). `GIVEN` is removed, `ALERT` is not a clause keyword, and `WHEN`/`DO` are one paired optional wrapper.
- The preamble is everything before `WHEN`; compiled JSON carries `preamble: list[dict]` (key omitted when empty). `help(<name>)` is Console-only and DEBUG-logged.
- Invariant: there is one vocabulary. Position decides whether a call is gated by a condition
(preamble vs `DO`). Call type decides how often a saved agent's preamble call runs.
  Pointers: [agents.js:3237](../../frontend/src/lib/command/grammars/agents.js#L3237) (leading `given` rejected), [agents.js:680](../../frontend/src/lib/command/grammars/agents.js#L680), [event_agents.py:593](../../backend/api/algo/event_agents.py#L593).
  Full history: CLAUDE_HISTORY.md.

**Saved cycle-agent preamble — per-type execution split; side effects once per activation (2026-10-23)** —
A SAVED agent's preamble runs in `run_cycle` via `_cycle_run_preamble()` ([agent_engine.py:3659](../../backend/api/algo/agent_engine.py#L3659)), before the `in_cooldown` short-circuit ([agent_engine.py:4118](../../backend/api/algo/agent_engine.py#L4118)). Per type:
- `help` and `debug(x)` run every cycle, never rate-limited, and make no DB claim.
- `alert` and non-debug `log` are windowed by the agent's own `cooldown_minutes` via `_cycle_preamble_alert_cooldown_ready()` ([agent_engine.py:3423](../../backend/api/algo/agent_engine.py#L3423)) on `Agent.preamble_alert_last_fired_at`.
- Everything else (`order`, `place_order`, `close_position`, `cancel_order`, and any other action) fires at most once per activation via the atomic claim in `_cycle_claim_preamble_activation()` ([agent_engine.py:3518](../../backend/api/algo/agent_engine.py#L3518)); a claim failure fails safe.
- `bracket` has no handler; it logs one WARNING per activation and is skipped ([agent_engine.py:3647](../../backend/api/algo/agent_engine.py#L3647)).
- Activation is a real inactive/paused → active transition in `_age_set_status` ([routes/agents.py:1209-1216](../../backend/api/routes/agents.py#L1209)), which NULLs both preamble markers. Editing an active agent's preamble does not re-arm it.
- A preamble-only statement's `conditions` are an always-true sentinel; `_cycle_agent_is_preamble_only()` ([agent_engine.py:3321](../../backend/api/algo/agent_engine.py#L3321)) returns before matches are buffered.
- Sim/bypass runs track these on `alert_state`, never the DB columns. Replay skips the whole preamble.
- Known gaps: `_age_validate_action_entries` ([routes/agents.py:1005](../../backend/api/routes/agents.py#L1005), [:1163](../../backend/api/routes/agents.py#L1163)) never validates `preamble`; MCP's `_res_flip_agent_status_db` ([routes/lab.py:1141](../../backend/api/routes/lab.py#L1141)) does not re-arm the one-shot; a preamble-only fire does not update `trigger_count`/`last_triggered_at`, so `/agents` shows "never fired" after its one-shot order went out.
- Invariant: a side-effecting preamble call never fires on a poll cycle. Only a real activation re-arms
it. Notification-shaped preamble entries are rate-limited by the agent's own cooldown. `help` and
`debug(x)` are never rate-limited.
  Tests: `backend/tests/test_agent_preamble_execution.py` (incl. `test_side_effecting_order_fires_exactly_once_across_multiple_poll_cycles`). Columns and migrations: [models.py](../../backend/api/models.py), `_migrate_agents_preamble*` ([database.py:1073](../../backend/api/database.py#L1073), [:1096](../../backend/api/database.py#L1096), [:1114](../../backend/api/database.py#L1114)); `actions_sim._replay_paper_trade`; `_age_set_status`; `test_side_effecting_order_fires_exactly_once_across_multiple_poll_cycles`. Full history: CLAUDE_HISTORY.md.

**`has_explicit_alert` — a DO-level `alert(...)` replaces the automatic rich alert (2026-10-23)** —
Set only when a `DO` clause compiles to a real `alert(...)` (a preamble alert does not set it). `run_cycle` ([agent_engine.py:4657-4660](../../backend/api/algo/agent_engine.py#L4657)) skips `_v2_send_rich_alert()` only when `has_explicit_alert is True and bool(agent.events)`.
- Console round-trip is sticky-false: `updateConsoleAgent()` ([consoleDispatch.js:550](../../frontend/src/lib/command/consoleDispatch.js#L550)) keeps the stored value only if it was already true, so a seed-style agent's `events` cannot silently flip to explicit-alert mode on a re-save.
- Pointers: [agents.js:5897](../../frontend/src/lib/command/grammars/agents.js#L5897) (DO-level `alert(...)` sets the flag), [events.py:425](../../backend/api/algo/events.py#L425), [events.py:461](../../backend/api/algo/events.py#L461) (tier threading).
- Opt-in: every existing row is `false`. Tests: `test_agent_preamble_execution.py::TestHasExplicitAlertStructWiring`, `frontend/src/lib/__tests__/consoleDispatch.test.js`. Full history: CLAUDE_HISTORY.md.

Invariant: a saved agent's breach-alert channel changes only through an explicit `alert(...)` in its
`DO`. Re-saving a row through Console must never flip `has_explicit_alert` by accident.


**`hedge_pct` — auto-staged hedge leg, DSL param and Chain-tab Hedge checkbox (2026-11-28)** — A further-OTM,
opposite-side option on the parent's underlying, expiry and type, sized to ~`hedge_pct`% of parent premium. Distinct from the
removed Bracket wing and from MCX netting; do not unify ([hedge_strike.py:12-20](../../backend/api/algo/hedge_strike.py#L12)).
- **DSL.** Optional number on `place_order` ([agent_grammar.yaml:1207](../../backend/config/grammars/agent_grammar.yaml#L1207)) and `order` ([:1307](../../backend/config/grammars/agent_grammar.yaml#L1307)); NFO options only.
- **Server.** `_action_place_order()` ([actions_live.py:1015](../../backend/api/algo/actions_live.py#L1015)) reads `params.hedge_pct` ([:1177](../../backend/api/algo/actions_live.py#L1177), [:1209](../../backend/api/algo/actions_live.py#L1209)). Helpers: `_al_hedge_precheck_symbol()` [:359](../../backend/api/algo/actions_live.py#L359), `_al_hedge_close_guard()` [:427](../../backend/api/algo/actions_live.py#L427), `_al_hedge_precheck_and_guard()` [:487](../../backend/api/algo/actions_live.py#L487), `_al_resolve_hedge_plan()` [:639](../../backend/api/algo/actions_live.py#L639), `_al_prepare_hedge_leg()` [:711](../../backend/api/algo/actions_live.py#L711), `_al_resolve_and_prepare_hedge()` [:777](../../backend/api/algo/actions_live.py#L777), `_al_handle_hedge_chase_outcome()` [:888](../../backend/api/algo/actions_live.py#L888), `_al_detect_hedge_pairing_issue()` [:927](../../backend/api/algo/actions_live.py#L927).
- **Strike search.** `resolve_hedge_strike()` ([hedge_strike.py](../../backend/api/algo/hedge_strike.py)) accepts a ±50% band (`_TOLERANCE_FRACTION` [:44](../../backend/api/algo/hedge_strike.py#L44)).
- **Never blocks the parent.** A close, non-option symbol or no in-tolerance candidate silently skips ([agent_grammar.yaml:1204-1206](../../backend/config/grammars/agent_grammar.yaml#L1204)). A post-dispatch exception alerts.
- **Chain tab.** Hedge checkbox [OptionChainTab.svelte:1563](../../frontend/src/lib/order/OptionChainTab.svelte#L1563); defaults 50% BUY / 25% SELL ([:135-136](../../frontend/src/lib/order/OptionChainTab.svelte#L135)). Staged by `_maybeStageHedgeLeg()` ([:873](../../frontend/src/lib/order/OptionChainTab.svelte#L873)) carrying `_hedgeParentKey`/`_hedgeParentSig` ([:921-922](../../frontend/src/lib/order/OptionChainTab.svelte#L921)); never a merge or netting target ([:708](../../frontend/src/lib/order/OptionChainTab.svelte#L708), [:735](../../frontend/src/lib/order/OptionChainTab.svelte#L735)); re-synced or removed on parent change ([:977-1006](../../frontend/src/lib/order/OptionChainTab.svelte#L977)).
- **Duplicated on purpose.** JS `resolveHedgeStrike()` ([spreadGate.js:165](../../frontend/src/lib/data/spreadGate.js#L165)) mirrors the Python rules ([hedge_strike.py:4-10](../../backend/api/algo/hedge_strike.py#L4)).
- **Console DSL gap (open).** The Console parser does not reference `hedge_pct`; saved agents carry it via the backend catalog only ([AGENTS_GRAMMAR_EBNF.md](../../docs/specs/AGENTS_GRAMMAR_EBNF.md), "Actions").
- Invariant: a hedge is never staged for a close, never blocks its parent, and never merges into a
  manually staged leg.
- **Close-guard ordering (2026-11-28, `f9708b2f9`, `ecd2ac906`).** The precheck and close guard run before `parent_task` is created ([actions_live.py:1190](../../backend/api/algo/actions_live.py#L1190), called at [:1176-1178](../../backend/api/algo/actions_live.py#L1176)), because a fast close fill could flatten the account before the position read in `_al_hedge_close_guard()` ([actions_live.py:427](../../backend/api/algo/actions_live.py#L427)). The slow half runs after dispatch.
- **Guard timeout.** `_AL_HEDGE_GUARD_TIMEOUT_S = 8` ([:484](../../backend/api/algo/actions_live.py#L484), [:535-538](../../backend/api/algo/actions_live.py#L535)); on timeout it fails safe to no hedge ([:542-550](../../backend/api/algo/actions_live.py#L542)). Deliberately not chase's 30s ([chase.py:1186](../../backend/api/algo/chase.py#L1186)); precedent `_BROKER_ORDERS_TIMEOUT = 8` ([orders_helpers.py:604](../../backend/api/routes/orders_helpers.py#L604)).
- **Post-dispatch exception alerts** via `_al_hedge_prepare_failure_alert()` ([:683](../../backend/api/algo/actions_live.py#L683), call [:855-858](../../backend/api/algo/actions_live.py#L855)).
- **Known residual, open (operator decision).** The guard timeout branch ([:542-550](../../backend/api/algo/actions_live.py#L542)) and the guard's generic `except Exception` ([:551-557](../../backend/api/algo/actions_live.py#L551)) skip the hedge with a WARNING only, no alert; the parent proceeds unhedged.
- Tests: `backend/tests/test_hedge_leg_actions.py` (timeout case [:1525-1545](../../backend/tests/test_hedge_leg_actions.py#L1525); call order [:1230-1260](../../backend/tests/test_hedge_leg_actions.py#L1230)).

Full incident history: CLAUDE_HISTORY.md.


## Hard rules (summary, moved from CLAUDE.md 2026-12-26)

Read these before touching this area; the sections below hold the full mechanism and tests.

- *`close_position` hold params (#223)*: `autorelease` or `hold_min` on the action always stages a HELD close, never a direct order. `autorelease` true releases after `hold_min` (default 15); false never releases by itself; absent keeps `release_timeout_minutes`. See [mcx-expiry.md](mcx-expiry.md) for the release checks.
- *Unified agent DSL*: there is one vocabulary. Position decides whether a call is gated by a condition (preamble vs `DO`). Call type decides how often a saved agent's preamble call runs.
- *Saved cycle-agent preamble*: a side-effecting preamble call never fires on a poll cycle. Only a real activation re-arms it. Notification-shaped preamble entries are rate-limited by the agent's own cooldown. `help` and …
- *`has_explicit_alert`*: a saved agent's breach-alert channel changes only through an explicit `alert(...)` in its `DO`. Re-saving a row through Console must never flip `has_explicit_alert` by accident.
- *`hedge_pct`*: a hedge is never staged for a close, never blocks its parent, and never merges into a manually staged leg.
