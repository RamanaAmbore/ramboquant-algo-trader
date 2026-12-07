# Plan: Loss-divergence total redesign, LIVE/LOCK pill merge, NavStrip gap

## Context

Three operator-requested changes, bundled into one implementation pass since they are small and independent (country-code/exchange-selection work is explicitly deferred to its own separate plan, per operator instruction).

1. **NavStrip P/M/H gap** — already implemented and verified (`frontend/src/lib/PositionStrip.svelte` gap 0.75rem → 0.5rem, test updated in `frontend/e2e/navstrip_pmh_gap.spec.js`, svelte-check clean). Just needs to ship in this same commit.

2. **`loss-positions-underlying-divergence` alert** — operator asked to raise the threshold to 5 lakh and evaluate "total account" instead of per-account. Investigation (Explore agent, confirmed via `agent_engine.py:3300-3353`, `grammar_tokens/metric_underlying_loss_divergence_signed.py`, `scope_positions_any_underlying.py`) found the alert is **already** cross-account (it sums every account's P&L for a given underlying before comparing) — the only dimension it currently splits by is **underlying**. So "total account" cannot mean "stop per-account splitting" (nothing does that); the operator confirmed (via AskUserQuestion) the intent is to **flatten further, to one single portfolio-wide number**, mirroring the existing `loss-positions-total` guard's pattern (`_portfolio_theoretical_loss_since_entry`/`_daily` in `grammar.py:824-885`).

3. **LIVE/LOCK pill merge** — today prod shows TWO elements that can both read "LOCK" simultaneously during a halt: the main `.algo-mode-badge` dropdown-trigger and a separate standalone `.algo-halt-toggle` button. Operator confirmed (via AskUserQuestion) the fix is to merge into **one pill** that is always clickable for a designated operator (click toggles live↔halt directly, confirm-dialog-gated, same as today), and purely inert/read-only for anyone else — this is "Design B" from the investigation, reusing all of today's `pickMode()`/`_commitMode()`/confirm-dialog plumbing untouched.

## Task

Redesign the divergence loss guard to a single portfolio-wide metric at a −500000 threshold with a live-row migration; merge the navbar's LIVE/LOCK badge and standalone toggle into one pill with the confirmed Design B interaction; ship the already-done NavStrip gap tweak in the same commit. All three are independent changes to separate files — no shared code path.

## Agents

- **backend**: Redesign `loss-positions-underlying-divergence` (`backend/api/algo/agent_engine.py` ~3300-3353) to a portfolio-total guard:
  - New metric resolver (new file, e.g. `backend/api/algo/grammar_tokens/metric_underlying_loss_divergence_total_signed.py`): for every underlying with position rows, compute `market − theo` using the existing `_metric_underlying_market_loss` (`metric_underlying_market_loss.py`) and `_underlying_theoretical_loss` (`grammar.py:558`) helpers — reuse them, don't reimplement. Skip (never zero-fill) any underlying where either side resolves to `None`. Sum only the underlyings that resolved; return `None` only if nothing resolved at all. Model the skip-not-zero-fill summation exactly on `_portfolio_theoretical_loss_since_entry`/`_daily` (`grammar.py:824-885`).
  - New rate leaves: `pnl_rate_abs`/`pnl_rate_pct` are keyed per-underlying and can't be reused as-is. Add a new module-level rate-history bucket in `agent_engine.py` (e.g. `PORTFOLIO_DIVERGENCE_RATE_KEY`), written once per tick, modeled directly on `PORTFOLIO_THEO_TOTAL_RATE_KEY`/`_update_portfolio_theo_total_history` (~line 900) including its composition guard (reset on any trade, or on an underlying flipping availability) so the rate window can't silently misrepresent a changed book. New resolvers mirroring `metric_theo_total_rate_abs.py`/`metric_theo_total_rate_pct.py`.
  - Update the agent spec: conditions use the new total metric (threshold **−500000**) plus the new rate metrics, all scoped `"positions.total"` (reuse `scope_positions_total.py`, exactly as `loss-positions-total` does). Revisit `cooldown_minutes` — it is currently `0` specifically to prevent one underlying's cooldown from silencing another's; with a single portfolio-wide latch that rationale is gone, so set a normal cooldown (pick something consistent with this file's other single-leaf critical alerts, e.g. 30–45 min). Update `name`/`description`/`long_name` to describe the new total-portfolio design, not per-underlying.
  - Add a migration: `_AE_CONTENT_MATCHED_COND_MIGRATIONS["loss-positions-underlying-divergence"]` must recognize the CURRENT per-underlying signed `-100000` shape as "old" and force-upgrade already-seeded rows to the new total `-500000` shape. If the description/long_name also needs syncing on existing rows, add a dedicated sync helper scoped to this one slug, following `_ae_sync_loss_positions_total_description()`'s pattern.
  - Before touching the OLD per-underlying metric/scope files (`metric_underlying_loss_divergence_signed.py`, `scope_positions_any_underlying.py`), grep for any other live caller (e.g. alert-body enrichment/breakdown rendering). Only remove if genuinely orphaned after this change; otherwise leave them in place — they are not required to be deleted.
  - Test coverage (write directly, or hand off specifics to backend-test — see below): the new metric's skip-vs-zero-fill behavior, the new rate bucket's composition guard, and the migration round-trip (old per-underlying shaped row → new total shape).

- **frontend**: Merge the LIVE/LOCK badge and standalone toggle into one pill in `frontend/src/routes/(algo)/+layout.svelte`:
  - Delete the standalone `.algo-halt-toggle` button blocks (desktop ~1402-1411, mobile ~1544-1553) and their CSS (~2953-2969).
  - Modify both mode-trigger `onclick` handlers (desktop ~1367, mobile ~1524): when `canToggleLiveLock` is true and `$executionMode` is `'live'` or `'halt'` (the prod case), clicking calls `pickMode($executionMode === 'live' ? 'halt' : 'live')` directly — reuse the existing confirm-dialog-gated `pickMode()`/`_commitMode()` flow (~785-862) completely unchanged, for both directions. Otherwise (dev, or a non-designated prod viewer), keep today's behavior exactly: open the dropdown if `_selectable.length > 0`, else no-op.
  - Simplify `_selectableDropdownModes()` (~682-683) so the dropdown is no longer involved in the prod live/halt toggle at all (it's now a direct click); keep `'halt'` excluded from the dropdown list as today (unchanged — it never had an entry).
  - Caret: must not render for the direct-toggle prod case (a single click, not a pick-from-list affordance) — only render when the DEV dropdown actually has entries, so a designated prod operator's pill is clickable but shows no misleading caret.
  - `mode-badge-degraded` and the mobile font-size fix need no change — both already key off `.algo-mode-badge`, which the merged pill still uses.
  - Confirm dev's own dropdown (idle/paper/sim/shadow/replay) and its `pickMode()` branches are completely untouched by this change — it's scoped to the prod live/halt pill only.
  - Also commit the already-made NavStrip gap change (`PositionStrip.svelte`, 0.75rem → 0.5rem) — no further edit needed there, just include it in this same commit.

- **playwright**: Update the three specs covering this control:
  - `halt_kill_switch.spec.js`: replace `.algo-halt-toggle` selectors with the merged `.mode-trigger[data-mode=...]` pill; re-verify confirm-dialog-before-POST for BOTH directions (live→halt and halt→live) now firing from the single pill's own click handler.
  - `execution_mode_lock_gating.spec.js`: re-verify `canToggleLiveLock:true` → pill clickable, triggers confirm flow; `canToggleLiveLock:false` → pill fully inert (no click effect, no caret); confirm exactly ONE pill-type element ever renders on prod (no duplicate "LOCK" anywhere) — this directly targets the duplication bug that motivated the merge.
  - `mode_pill_color_consistency.spec.js`: rewrite the brittle source-regex assertions (the `class="algo-mode-badge algo-halt-toggle"` substring, the old dropdown-filter expression, the `disabled={$executionMode === 'halt'}` substring) to match the new single-pill source; confirm both `[data-mode='live']` CSS rules (halo + palette, lines ~2086-2088 and ~2927) are untouched.

- **backend-test**: Write/extend pytest coverage for the new total-divergence metric and rate bucket (skip-not-zero-fill summation across underlyings with one unresolved, cross-account sum within an underlying, composition-guard reset on trade/availability flip) and the migration (old per-underlying `-100000` row force-upgrades to new total `-500000` shape). Update `backend/tests/test_loss_agents.py`'s pinned `-100000` condition/migration-safety tests to the new `-500000` total shape. In `backend/tests/test_underlying_loss_divergence_tokens.py`, retire only the tests specifically pinning per-underlying latch *isolation* for this one agent (they become obsolete under one portfolio-wide latch) — leave any generic latch/hydration mechanics tests alone if other agents still exercise them through this same metric family.

- **doc**: Update CLAUDE.md's "Per-underlying divergence alert is SIGNED" entry to describe the new portfolio-total design (new metric name, −500000 threshold, revised cooldown, the migration), in the same style as the adjacent `loss-positions-total` entry. Append a dated addendum to the "Execution-mode iteration 3" entry describing the pill merge (single unified pill, confirmed Design B semantics, standalone button removed) without altering the unchanged designated-only-gating description. Check `docs/specs/EXECUTION_MODES_SPEC.md` for any two-pill UI description and update if present.

## Tests

- pytest: yes
- svelte-check: yes
- playwright: yes (`halt_kill_switch`, `execution_mode_lock_gating`, `mode_pill_color_consistency`, plus the already-green `navstrip_pmh_gap` and `derivatives_payoff_toggle_relocation`)

## Commit message

```
fix(agents): flatten underlying-divergence loss guard to one portfolio-wide number at -5L
feat(execution): merge LIVE/LOCK badge and standalone toggle into one actionable pill
fix(navstrip): tighten P/M/H gap to 0.5rem
```
(Refine against the real diff per /impl's own commit-message verification step.)

## Done when

- `loss-positions-underlying-divergence` fires exactly once, portfolio-wide, at −500000, with a correct migration upgrading any already-seeded per-underlying row; full pytest suite green including new/updated tests; broker/API coverage thresholds hold.
- The navbar shows exactly one LIVE/LOCK pill on prod — directly clickable (confirm-gated, both directions) for a designated operator, fully inert for everyone else, no duplicate "LOCK" text anywhere; svelte-check 0 errors; the three updated Playwright specs green.
- NavStrip P/M/H gap confirmed shipped at 0.5rem.
- Every existing invariant (confirm-before-POST, designated-only gating, fail-closed prod `allowed_modes` fallback, dev's untouched 5-mode dropdown) still holds per the updated specs.
