/**
 * symbolStoreMergeWiring.test.js — source-grep coverage confirming
 * symbolStore.svelte.js actually wires the pure arbitration logic in
 * symbolStoreArbitration.js (`computeSymbolMerge` / `recomputeDayChange`)
 * the way the real merge/hydrate paths need it to, plus a drift-guard
 * pinning `STALE_THRESHOLD_MS` to the SAME value as
 * tickStaleness.svelte.js's `TICK_STALE_MS`.
 *
 * symbolStore.svelte.js has top-level `$state(...)` calls and can't be
 * imported directly in this harness — same constraint documented in
 * symbolStoreArbitration.js's own header and every other `*.svelte.js`
 * test file in this directory (symbolStorePersist.test.js,
 * symbolStoreDirtySyms.test.js).
 *
 * Five quality dimensions:
 *  1. SSOT   — source-scan reads the real shipped file, not a stale copy;
 *              the STALE_THRESHOLD_MS/TICK_STALE_MS drift-guard reads BOTH
 *              real files so the two literals can never silently diverge.
 *  2. Perf   — no behavior under test here is perf-sensitive; this file is
 *              purely a wiring/drift guard.
 *  3. Stale  — regression-guards the exact "do NOT bump ltp_ts on a stale
 *              REST reclaim" shape documented in the plan (a sawtooth-
 *              freeze bug class), and that day_change/day_change_pct are
 *              recomputed at hydration time too, not only on the next write.
 *  4. Reuse  — confirms `_mergeSymbolWrite` delegates to the real
 *              `computeSymbolMerge`/`recomputeDayChange` rather than
 *              re-implementing the decision logic inline a second time.
 *  5. UX     — a cold-loaded cached entry must show the correct
 *              day_change/day_change_pct immediately, not just after the
 *              next live write (point 3's "Done when" criterion).
 */

import { describe, it, expect } from 'vitest';
import symbolStoreSrc from '$lib/data/symbolStore.svelte.js?raw';
import symbolStoreArbitrationSrc from '$lib/data/symbolStoreArbitration.js?raw';
import tickStalenessSrc from '$lib/data/tickStaleness.svelte.js?raw';

describe('symbolStore.svelte.js — _mergeSymbolWrite delegates to computeSymbolMerge (real wiring)', () => {
  const src = symbolStoreSrc;

  it('imports computeSymbolMerge and recomputeDayChange from symbolStoreArbitration.js', () => {
    const importLine = src.split('\n').find((l) => l.includes("from './symbolStoreArbitration.js'"));
    expect(importLine, 'symbolStoreArbitration.js import line not found').toBeTruthy();
    expect(importLine).toContain('computeSymbolMerge');
    expect(importLine).toContain('recomputeDayChange');
    expect(importLine).toContain('sessionBoundaryMs');
  });

  it('_mergeSymbolWrite calls computeSymbolMerge with { now, boundaryMs } and no longer re-implements the field loop inline', () => {
    const idx = src.indexOf('function _mergeSymbolWrite(');
    expect(idx).toBeGreaterThan(-1);
    const end = src.indexOf('\n}', idx);
    const block = src.slice(idx, end);
    expect(block).toContain('computeSymbolMerge(prev, fields, ts, {');
    expect(block).toContain('now: Date.now()');
    expect(block).toContain('boundaryMs: sessionBoundaryMs()');
    // The old inline per-field arbitration loop must be gone from this file.
    expect(block).not.toMatch(/for \(const \[k, raw\] of Object\.entries\(fields\)\)/);
  });

  it('symbolStore.set(key, next) is still immediately followed by _dirtySyms.add(key) (dirty-syms wiring preserved)', () => {
    const setIdx = src.indexOf('symbolStore.set(key, next);');
    expect(setIdx, 'symbolStore.set(key, next) call not found').toBeGreaterThan(-1);
    const after = src.slice(setIdx, setIdx + 120);
    expect(after).toContain('_dirtySyms.add(key);');
  });

  it('_hydrate() recomputes day_change/day_change_pct from the cached ltp/close pair before writing into the store (point 3 "Done when": correct even on cold load, not only after the next write)', () => {
    const idx = src.indexOf('function _hydrate()');
    expect(idx).toBeGreaterThan(-1);
    const end = src.indexOf('})();', idx);
    const block = src.slice(idx, end);
    expect(block).toContain('recomputeDayChange(');
    // The recompute must run BEFORE the set() call that publishes the entry.
    const recomputeIdx = block.indexOf('recomputeDayChange(');
    const setIdx = block.indexOf('symbolStore.set(');
    expect(recomputeIdx).toBeGreaterThan(-1);
    expect(setIdx).toBeGreaterThan(-1);
    expect(recomputeIdx).toBeLessThan(setIdx);
  });

  it('the local _LTP_FIELDS/_NUMERIC_FIELDS constants were removed (field classification now lives solely in symbolStoreArbitration.js)', () => {
    expect(src).not.toMatch(/const _LTP_FIELDS\s*=/);
    expect(src).not.toMatch(/const _NUMERIC_FIELDS\s*=/);
  });
});

describe('symbolStoreArbitration.js — computeSymbolMerge does not bump ltp_ts on a stale REST reclaim (sawtooth-freeze regression guard)', () => {
  it('the ltp_ts stamp-bump still uses Math.max(effectiveStoredLtpTs(...), ltp_ts) — a REST write\'s ltp_ts=0 can never win that max, so a reclaim never re-arms the stale guard', () => {
    const idx = symbolStoreArbitrationSrc.indexOf('export function computeSymbolMerge(');
    expect(idx).toBeGreaterThan(-1);
    const end = symbolStoreArbitrationSrc.indexOf('\n}', idx);
    const block = symbolStoreArbitrationSrc.slice(idx, end);
    expect(block).toMatch(/next\.ltp_ts = Math\.max\(effectiveStoredLtpTs\(next\.ltp_ts, boundaryMs\), ltp_ts\);/);
  });
});

describe('STALE_THRESHOLD_MS matches tickStaleness.svelte.js\'s TICK_STALE_MS (drift guard)', () => {
  it('both files declare the identical 75_000 (75s) literal', () => {
    expect(symbolStoreArbitrationSrc).toMatch(/export const STALE_THRESHOLD_MS = 75_000;/);
    // tickStaleness.svelte.js's own fallback literal (the window override
    // for Playwright aside, this is the real production value).
    expect(tickStalenessSrc).toMatch(/return 75_000;/);
  });
});
