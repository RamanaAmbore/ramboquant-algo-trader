# Plan: Days-to-expiry "what-if" slider below the Payoff chart

## Context

Operator wants a slider below the Payoff chart, defaulting to the position's real current DTE, that lets an operator simulate "what would this payoff curve look like if N days had passed" — a what-if time-decay tool. Moving the slider recomputes the SAME "Today P&L" curve already rendered (not a new curve type), down to N=0 matching the existing expiry curve by construction. Styling must match the app's existing conventions.

Investigation confirmed the underlying math already generalizes cleanly: `backend/api/algo/derivatives.py`'s `_black_scholes_vec`/`_black_76_vec` take `T_years` as a plain argument, and `_accumulate_leg_slice(legs, S_grid, elapsed, r)` (line 1710) already reprices "as if `elapsed` fraction of time-to-expiry has passed" — this is the existing mechanism that already powers the app's current "intermediate DTE" curves (`multileg_intermediate_curves`, line 1739). At `elapsed=1` (T→0) it collapses to intrinsic value, which is exactly the existing expiry curve — so the slider's N=0 position matches the expiry curve with no special-casing needed.

What's NOT already there: the `/strategy-analytics` endpoint (`backend/api/routes/options.py`, `StrategyRequest` at line 755) has no field to request "reprice as if N days remain" for one arbitrary, continuous, caller-supplied value — only a fixed, pre-spaced `time_slices` count (capped at 5). This needs a small new backend parameter, not just a frontend change. The real current DTE already flows end-to-end today (`days_to_expiry()` → `StrategyResponse.days_to_expiry` → `payoffDisplay.dte` → `OptionsPayoff`'s existing `dte` prop, declared but not currently rendered as a control) — no new plumbing needed for the slider's default value.

No dedicated Slider component exists in this codebase; the only `<input type="range">` precedent is `frontend/src/lib/ReplayScrubber.svelte` (amber `accent-color: #fbbf24`, dark translucent `.rs-shell` wrapper, uppercase slate title) — this is the styling template to match, not a new palette.

## Design

**1. Backend — new request parameter, reusing existing math.**
- Add `as_of_days: float | None = None` to `StrategyRequest` (`backend/api/routes/options.py:755`).
- In `_strategy_aggregate`/`_strategy_compute_curves` (`options.py:1998`): when `as_of_days` is supplied, compute `elapsed = 1 - clamp(as_of_days, 0, current_dte_days) / current_dte_days` (guard `current_dte_days <= 0` → `elapsed = 1`, i.e. already at/past expiry) and call `_accumulate_leg_slice(resolved_legs, S_grid, elapsed, r)` (`derivatives.py:1710`) to produce the curve that REPLACES the normal `today_value` output — everything else in the response (expiry curve, greeks, margins, etc.) is computed exactly as today, unaffected.
- Cache safety: mirror the existing `eval_T<=0` cache-bypass pattern (`_strategy_compute_curves`, lines 2020-2046) — any non-null `as_of_days` request bypasses the leg-curve cache entirely (never poisons it for the default "today" case), same reasoning CLAUDE.md already documents for the real `eval_T<=0` case.
- `as_of_days=None` (the default, no param sent) is a complete no-op — byte-identical existing behavior for every other caller of this endpoint.

**2. Frontend — a new slider control inside `OptionsPayoff.svelte`, below the chart's SVG stack, above `.payoff-legend`.**
- New `<input type="range">` row, placed as a new sibling block right after the chart's `</svg>` close (~line 2374) and before `.payoff-legend` (~line 2418) — the exact placement the operator confirmed.
- Range: integer whole-day steps, `min=0`, `max=Math.ceil(dte)` (the `dte` prop already flowing in today), default value = `Math.round(dte)` on mount/strategy change. Rationale for integer steps over continuous: a trading "what if N days pass" mental model is naturally day-granular; the existing `dte` prop can be fractional (intraday), but the slider itself doesn't need sub-day precision to be useful — state this as the plan's chosen default, confirm no objection during review.
- Styling: reuse `ReplayScrubber.svelte`'s `.rs-shell`/`.rs-slider` CSS pattern (amber `accent-color`, dark translucent shell, uppercase slate label) — do not invent new colors or a new shell look.
- Behavior: moving the slider debounces (~200ms after the user stops dragging) a re-fetch of `/strategy-analytics` with `as_of_days` set to the slider's current value; the response's `today_value` curve replaces what `pathToday` already renders — no new curve-drawing code needed, the existing rendering path for "Today P&L" is reused as-is, just fed a different data source while the slider is non-default. At slider value 0, the returned curve matches the expiry curve by construction (confirmed via the backend's own `elapsed=1` collapse-to-intrinsic behavior) — add a lightweight assertion of this in the e2e test, not a special frontend code path.
- Resetting: moving the slider back to its default (current real DTE) should request `as_of_days=None` again (or simply the current DTE, which is numerically equivalent) so the view returns to byte-identical normal behavior, not a separately-coded "reset" branch.

## Agents

- **backend**: Implement the new `as_of_days` parameter end-to-end (request field, `_strategy_aggregate`/`_strategy_compute_curves` wiring, cache-bypass). Write pytest coverage: `as_of_days=None` is a no-op (byte-identical to today's response for a fixed fixture), a mid-range value produces a curve between today's and expiry's, `as_of_days=0` matches the expiry curve exactly for a fixture, and the cache is never poisoned by a non-null `as_of_days` request (a subsequent default request still gets the correctly-cached normal curve).
- **frontend**: Implement the new slider control in `OptionsPayoff.svelte` per the design above — markup, styling (reusing `ReplayScrubber.svelte`'s CSS pattern), debounced re-fetch wiring, default/reset behavior. Write Vitest coverage for the debounce/default-value logic if it's isolable as a pure function; otherwise rely on the Playwright spec below for behavioral coverage.
- **playwright**: New e2e spec confirming: the slider defaults to the strategy's real current DTE on load; dragging it to 0 produces a curve matching the existing expiry curve (compare the rendered "Today P&L" dart position/value against the existing "Exp P&L" dart); dragging to an intermediate value changes the curve away from both the default and the expiry position; resetting to the default DTE restores the original curve.
- **doc**: Update CLAUDE.md (new dated entry near the existing Payoff-chart entries) and `docs/specs/PULSE_SPEC.md`/derivatives-relevant spec documenting the new `as_of_days` parameter and the slider control, once the above lands and real line numbers are available.

## Tests

- pytest: yes
- vitest: yes (if the debounce/default logic is isolable)
- playwright: yes
- svelte-check: yes

## Commit message

```
feat(derivatives): add a what-if days-to-expiry slider below the Payoff chart, backed by a new as_of_days reprice parameter on /strategy-analytics
```

## Done when

- The slider renders below the Payoff chart, above the legend row, styled consistently with `ReplayScrubber.svelte`'s existing conventions.
- It defaults to the strategy's real current DTE on load.
- Moving it to 0 reproduces the existing expiry curve exactly (same backend math path, confirmed by test).
- `as_of_days=None`/default requests are provably unaffected (no regression to the existing curve for every other caller of `/strategy-analytics`).
- pytest, vitest (where applicable), svelte-check, and the new Playwright spec all green.
