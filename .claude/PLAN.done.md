# Plan: Execution-mode iteration 3 — LOCK gating, label, mode-pill linkage, Payoff chart cleanup

## Context

Resuming the execution-mode audit iteration 3 work. The two P1 fixes from that audit (fresh HALT
read per fan-out row, HALT-deferred chase re-verification) are already committed and deployed —
confirmed live on both dev and prod at `182cf5a18`. This plan covers the remaining items the
operator raised in this session:

1. Investigation found a real inconsistency: the navbar's actual HALT/LIVE toggle route
   (`ExecutionController`, `admin_guard`) admits both `admin` and `designated`, while the Settings
   page's route for the same flag (`manage_settings` cap) is `designated`-only. Operator decision:
   **designated is the sole role allowed to lock (HALT) or unlock (LIVE) trading** — narrow the
   navbar path to match, not widen the Settings path.
2. No HALT→LOCK rename was ever formally documented anywhere (checked CLAUDE.md, the execution
   modes spec, docs, and git log) — this was a misstatement in an earlier summary. Operator wants
   the user-facing label to read "LOCK" without an invasive full-codebase rename of the
   `halt_live_trading` flag, internal mode value, or any of the dozens of existing log
   lines/tests/specs that say HALT.
3. The navbar's "5/5" pill is broker connectivity health (accounts loaded vs configured) —
   unrelated to execution mode. Agreed: don't merge it into the mode pill (would hide independent
   failure info); instead, visually link them — the mode pill takes a warning treatment when
   connectivity is degraded.
4. Also found, while investigating: the frontend's `allowedModes` fallback (on any `GET /mode`
   fetch failure, e.g. a 403 for a weaker role) defaults to `['live','halt']` unconditionally on
   prod — meaning a trader/risk/partner currently sees a HALT button that would then 403 if
   clicked. This is a real bug the designated-only fix should also close.
5. Separately, the operator asked to relocate the Payoff chart's Holdings toggle (currently at the
   bottom of the chart, in `.payoff-legend`) and Draft toggle (currently top-right of the
   *CardHeader*, next to the download/fullscreen icons) into the chart canvas's own top-right
   corner — which is genuinely empty space mirroring the existing top-left Spot/DTE/σ overlay —
   stacked in two rows, to reclaim the bottom strip.

The Market Outlook 05:30 refresh investigation is still running in the background and is NOT part
of this plan — it will be handled as a separate follow-up once that agent reports back.

## 1. Backend — designated-only LOCK/UNLOCK enforcement

**File:** `backend/api/routes/execution.py`

- In `set_mode()` (~line 1682), right after `user, role = _sm_resolve_identity(request)` (~1777),
  add: when `target in ("live", "halt")`, raise `HTTPException(403, "Only the designated partner
  can lock or unlock live trading")` unless `role == "designated"`. This only narrows the
  already-prod-only live/halt targets — dev-only targets (paper/shadow/sim/replay/idle) keep their
  existing `admin_guard` (admin+designated) gating unchanged, since the operator's ask was
  specifically about lock/unlock, not session/driver ownership.
- In `get_mode()` (~line 1649), add `request: "Request | None" = None` param (mirroring
  `set_mode`'s own signature) and resolve `_, role = _sm_resolve_identity(request)`. Add a new
  field to `ExecutionModeResponse` — `can_toggle_live_lock: bool`, true iff `role == "designated"`.
  This is the one source of truth the frontend gates its interactive controls on; it is NOT a
  second, independent check — it mirrors the exact same role test `set_mode()` enforces.
- Check `backend/api/schemas.py` (or wherever `ExecutionModeResponse` is defined) for the model
  definition to add the field.
- Leave the Settings-page route (`PATCH /api/admin/global-switches`, `manage_settings` cap,
  already `designated`-only) untouched — it already matches the desired outcome.

## 2. Frontend — gate the interactive controls, fix the unsafe fallback, swap the label

**File:** `frontend/src/routes/(algo)/+layout.svelte` (desktop block ~1274-1316, mobile block
~1418-1447, dropdown render ~1476-1482, `allowedModes` fetch ~657-699)

- Add `let canToggleLiveLock = $state(false)` populated from `res.can_toggle_live_lock` alongside
  the existing `allowedModes = res.allowed_modes` assignment (~676).
- Fix the unsafe fallback (~688-699): remove the `['live','halt']` default on a fetch failure —
  fail closed to `[]` instead, so a role that can't even reach `GET /mode` (403) sees no mode UI at
  all, rather than a fabricated privileged state.
- Standalone HALT button (desktop ~1306-1315, mobile ~1440-1447): add `canToggleLiveLock` to the
  existing `{#if}` guard (alongside `allowedModes.includes('halt')`), so only the designated role
  sees it. Non-designated (including admin) sees the read-only mode badge but not this button.
- Dropdown's "live" entry (~1482, `allowedModes.filter((x) => x !== 'halt')`): on prod, this is the
  only way to switch out of HALT back to LIVE — needs the same `canToggleLiveLock` gate for the
  `live` item specifically when `is_prod` (the dropdown is otherwise unaffected on dev, where
  `live` isn't a selectable dev mode at all).
- Label swap: add a small `displayModeLabel(mode)` helper that returns `'LOCK'` for `'halt'` and
  the mode's own uppercase value otherwise. Use it at the mode-badge text (~1282,
  `{($executionMode ?? 'live').toUpperCase()}`), the standalone button's literal `HALT` text (~1313
  and its mobile twin ~1447), and in the two tooltip strings (~1310-1312) that currently say
  "halted"/"HALT" — reword to "locked"/"LOCK". The underlying `$executionMode === 'halt'` checks,
  `data-mode="halt"` attributes, and CSS class names (`algo-halt-toggle`, etc.) are UNCHANGED — this
  is a display-only swap, not a rename of the flag or internal mode value.
- Mode-pill/connectivity visual link: where the broker chip's `_chipState` is computed (~1354,
  `brokerChipState(_worst, _idle)`), read the same resolved state where the mode badge renders
  (~1276) and apply a warning class (e.g. `mode-badge-degraded`) to `.algo-mode-badge` whenever
  `_chipState` is not the healthy/green state — a CSS-only addition (warning border/outline), never
  changing the badge's own text/value.

## 3. Payoff chart — relocate Holdings + Draft into the canvas's empty top-right corner

**Files:** `frontend/src/lib/OptionsPayoff.svelte` (Holdings toggle ~2456-2469, `.payoff-legend`
~2361-2473, `.payoff-stats` top-left overlay ~2775-2795, `.payoff-reset` zoom pill ~2605-2623),
`frontend/src/routes/(algo)/admin/derivatives/+page.svelte` (Draft toggle ~6133-6144, inside
CardHeader's `right()` snippet ~6119-6145)

- Move the Holdings toggle out of `.payoff-legend` (bottom row) into a new absolutely-positioned
  wrapper inside `.payoff-svg-stack`, top-right, mirroring `.payoff-stats`'s existing top-left
  placement (`position:absolute; top:0.5rem`), but `right` instead of `left`. Reuse the existing
  `.legend-toggle`/`.legend-toggle-on` pill classes verbatim — no new CSS, just a new position.
- Move the Draft toggle out of the CardHeader `right()` snippet into the same new top-right wrapper,
  stacked as the second row beneath Holdings. Reuse `.payoff-draft-toggle` verbatim. The toggle's
  own gating logic (`candidatePositions.some(c => c.source === 'draft')`) and click handler are
  unchanged — only its render location moves. This requires passing the toggle's state/handler from
  `+page.svelte` down into `OptionsPayoff.svelte` as a prop (or lifting it, whichever this
  component's existing prop-passing convention already uses for other cross-component toggles —
  check how `OptionsPayoff.svelte` already receives other callback props before choosing).
- Must clear the conditional `.payoff-reset` zoom pill's existing `right: 2.3rem` reservation — the
  two-row toggle stack should sit above/beside it without overlapping when both are visible.
- `.payoff-legend` (the bottom row) keeps its other legend chips (Today/Day/Exp P&L/Breakeven/Spot)
  unchanged — only the Holdings toggle leaves that row, narrowing it, which is the "reclaimed
  whitespace" the operator asked for.

## Agents

- `frontend`: items 2 and 3 above (navbar gating/label/pill-link, Payoff chart relocation) — one
  agent, since both touch overlapping navbar/derivatives frontend conventions and are easier to keep
  consistent in one pass.
- `backend`: item 1 above (designated-only enforcement + `can_toggle_live_lock` field).
- `backend-test`: cover the new 403 enforcement (designated succeeds, admin now refused for
  live/halt targets specifically, dev-only targets unaffected) and the `can_toggle_live_lock` field
  on `GET /mode`.
- `playwright`: cover the frontend gating (non-designated sees no HALT button / no live dropdown
  entry on prod, degraded connectivity shows the mode-badge warning treatment) and the Payoff chart
  layout (Holdings + Draft render top-right in two rows, bottom legend row no longer shows
  Holdings).
- `doc`: update CLAUDE.md's "Execution modes" section with the designated-only LOCK/UNLOCK
  invariant and the LOCK label convention; update `docs/specs/EXECUTION_MODES_SPEC.md` similarly.

## Tests
- pytest: yes
- svelte-check: yes
- playwright: yes

## Commit message

Two commits, in order:

`fix(execution): iteration-3 — designated-only LOCK/UNLOCK; LOCK label; mode-pill connectivity link`
`fix(derivatives): iteration-3 — relocate Payoff Holdings/Draft toggles to top-right, two rows`

## Done when

- A `designated`-role caller can flip LIVE↔HALT via the navbar; an `admin`-role caller gets a 403
  on the same action and sees no HALT button or live-dropdown-entry on prod.
- The HALT button and mode badge display "LOCK" instead of "HALT" to the operator; the
  `halt_live_trading` flag, `$executionMode` value, `data-mode` attributes, and CSS class names are
  byte-identical to before.
- The mode badge shows a visibly different (warning) treatment when broker connectivity is
  degraded, without changing its text.
- The Payoff chart's bottom legend row no longer shows the Holdings toggle; both Holdings and Draft
  render in the canvas's top-right corner, stacked two rows, with no visual collision with the
  conditional zoom-reset pill.
- Full backend suite green, svelte-check 0 errors, new Playwright specs pass.
- Committed to `workshop`, then `/ddev` and `/dprod` run (operator said "deploy") — all three
  branches end in sync at the same commit.
