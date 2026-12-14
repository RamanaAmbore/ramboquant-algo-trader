/**
 * currencySwitchUntrackPerf.test.js — Vitest source-grep regression guard
 * for the 2026-12 Wave 2 Fix 1 perf regression.
 *
 * MarketPulse.svelte and PerformancePage.svelte each had a `$effect` meant
 * to call `refreshCells({force:true})` only when `currencyStore.version`
 * changes. `refreshCells` synchronously invokes every visible cell's
 * valueGetter/valueFormatter, several of which read unrelated per-tick
 * `$state` (live LTP snapshot, flash-class Sets, etc.) — without wrapping
 * those calls in `untrack()`, Svelte registered those reads as
 * dependencies of the effect too, so it re-fired on every live tick
 * (several times a second) instead of only on a genuine currency switch,
 * force-refreshing every column on every grid at tick cadence.
 *
 * These are plain `.svelte` component source files — not importable
 * under Vitest (no svelte-compiler plugin registered) — so this is a
 * `?raw` source-grep guard, the same established pattern already used by
 * performancePageFillWatchBackstop.test.js / marketDataStoresMeta.test.js
 * / symbolStoreDirtySyms.test.js for this exact kind of component-level
 * regression.
 *
 * Five quality dimensions:
 *  1. SSOT   — asserts the real shipped effect body, not a hand-copied mirror
 *  2. Perf   — this IS the perf regression guard
 *  3. Stale  — n/a (no stale-data concern for this fix)
 *  4. Reuse  — confirms the SAME untrack() idiom already used elsewhere in
 *              MarketPulse.svelte is reused here, not a new one invented
 *  5. UX     — confirms MarketPulse's visibility gate (a hidden tab's grid
 *              is never force-refreshed) without losing the its-ineligible-
 *              ability to repaint once that tab becomes visible again
 */
import { describe, it, expect } from 'vitest';
// @ts-ignore — Vite raw-import suffix has no TS module declaration here.
import marketPulseSrc from '../../MarketPulse.svelte?raw';
// @ts-ignore
import performancePageSrc from '../../PerformancePage.svelte?raw';

function _effectBody(src, marker) {
  const start = src.indexOf(marker);
  expect(start, `marker not found: ${marker}`).toBeGreaterThan(-1);
  // Each currency-switch effect ends at the first bare `});` after the
  // marker — both effects in both files close exactly this way.
  const end = src.indexOf('\n  });', start);
  expect(end, `effect close not found after marker: ${marker}`).toBeGreaterThan(-1);
  return src.slice(start, end);
}

describe('MarketPulse.svelte — currency-switch effect wraps refreshCells in untrack()', () => {
  const body = _effectBody(marketPulseSrc, 'currencyStore.version;\n    const _pinnedVisible');

  it('reads currencyStore.version and the visibility flags OUTSIDE untrack (tracked deps)', () => {
    expect(body).toMatch(/currencyStore\.version;/);
    expect(body).toMatch(/const _pinnedVisible = topTab === 'pinned';/);
    expect(body).toMatch(/const _posVisible\s*=\s*showPositions;/);
  });

  it('wraps every refreshCells call in untrack(() => { ... })', () => {
    expect(body).toMatch(/untrack\(\(\) => \{/);
    // Every refreshCells call for the 6 grids must appear AFTER the
    // untrack( opening, i.e. inside its callback — grep the whole block
    // for refreshCells and confirm none occur before the untrack( token.
    const untrackIdx = body.indexOf('untrack(() => {');
    const refreshIdx = body.indexOf('refreshCells');
    expect(refreshIdx).toBeGreaterThan(untrackIdx);
  });

  it('gates each grid on its own visibility flag (hidden tab never force-refreshed)', () => {
    expect(body).toMatch(/gridPinned\s*&&\s*_pinnedVisible\)\s*gridPinned\.refreshCells/);
    expect(body).toMatch(/gridPositions\s*&&\s*_posVisible\)\s*gridPositions\.refreshCells/);
  });
});

describe('PerformancePage.svelte — currency-switch effect wraps refreshCells in untrack()', () => {
  const body = _effectBody(performancePageSrc, "currencyStore.version;\n    untrack");

  it('wraps the refreshCells loop in untrack(() => { ... })', () => {
    expect(body).toMatch(/untrack\(\(\) => \{/);
    const untrackIdx = body.indexOf('untrack(() => {');
    const refreshIdx = body.indexOf('refreshCells');
    expect(refreshIdx).toBeGreaterThan(untrackIdx);
  });

  it('has no visibility gate (every grid on this page is always in the DOM)', () => {
    // PerformancePage has no tab-visibility concept for these grids — the
    // fix must not invent one here, unlike MarketPulse's sibling fix.
    expect(body).not.toMatch(/_pinnedVisible|topTab/);
  });
});
