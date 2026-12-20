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

import { describe, it, expect, vi, afterEach } from 'vitest';
import symbolStoreSrc from '$lib/data/symbolStore.svelte.js?raw';
import symbolStoreArbitrationSrc from '$lib/data/symbolStoreArbitration.js?raw';
import tickStalenessSrc from '$lib/data/tickStaleness.svelte.js?raw';
import { sessionBoundaryMs } from '$lib/data/symbolStoreArbitration.js';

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

// ── Defect 4 (Fix B, 2026-12-14) — LTP_FIELD_STALE_MS drift guard ───────────

describe('LTP_FIELD_STALE_MS matches symbolStore.svelte.js\'s own _PRUNE_AGE_MS (drift guard)', () => {
  it('both files declare the identical 7-day literal', () => {
    expect(symbolStoreArbitrationSrc).toMatch(/export const LTP_FIELD_STALE_MS = 7 \* 24 \* 60 \* 60 \* 1000;/);
    expect(symbolStoreSrc).toMatch(/const _PRUNE_AGE_MS = 7 \* 24 \* 60 \* 60 \* 1000;/);
  });

  it('symbolStore.svelte.js imports LTP_FIELD_STALE_MS from symbolStoreArbitration.js and uses it in _hydrate()', () => {
    const importLine = symbolStoreSrc.split('\n').find((l) => l.includes("from './symbolStoreArbitration.js'"));
    expect(importLine).toContain('LTP_FIELD_STALE_MS');

    const idx = symbolStoreSrc.indexOf('function _hydrate()');
    const end = symbolStoreSrc.indexOf('})();', idx);
    const block = symbolStoreSrc.slice(idx, end);
    expect(block).toContain('LTP_FIELD_STALE_MS');
    // The stale-ltp blank must run BEFORE the day_change recompute, same
    // ordering requirement as the Defect 3 recompute check above.
    const blankIdx = block.indexOf('delete (/** @type {any} */ (snap).ltp);');
    const recomputeIdx = block.indexOf('recomputeDayChange(');
    expect(blankIdx).toBeGreaterThan(-1);
    expect(recomputeIdx).toBeGreaterThan(blankIdx);
  });
});

// ── Defect 4 back-compat gap (2026-12-14) — hydrate-time session-boundary
// blank for an entry with NO ltp_written_at at all ───────────────────────
//
// Fix B's blanking (tested above) only fires when `ltp_written_at` is
// present and aged past LTP_FIELD_STALE_MS. Every entry cached BEFORE Fix B
// shipped has no `ltp_written_at` field at all, so that branch can never
// reach it. This closes the real live incident directly: a months-old
// GOLD futures `ltp_ts` served as "current" from localStorage during a
// closed weekend, because nothing had ever invalidated it.
//
// _hydrate() can't be called directly (top-level `$state`, module-eval side
// effects), so the exact logic added to the real file is mirrored here
// (same convention as every other *.svelte.js test in this directory) and
// the real file is source-grepped to confirm it's actually wired in.

/**
 * Mirrors the new `else if (_ltpWrittenAt === 0)` branch added to
 * symbolStore.svelte.js's `_hydrate()` function.
 * @param {Record<string, any>} snap
 * @param {number} boundaryMs
 * @returns {Record<string, any>}
 */
function hydrateBackCompatBlankMirror(snap, boundaryMs) {
  const s = { ...snap };
  const ltpWrittenAt = Number(s.ltp_written_at) || 0;
  if (ltpWrittenAt === 0) {
    const ltpTs = Number(s.ltp_ts) || 0;
    if (ltpTs > 0 && ltpTs < boundaryMs) {
      delete s.ltp;
      s.ltp_ts = 0;
    }
  }
  return s;
}

describe('hydrate back-compat blank (mirror) — pre-Fix-B entry with no ltp_written_at', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('blanks a stale pre-Fix-B ltp whose ltp_ts predates the CURRENT session boundary (the real incident: a months-old GOLD future tick)', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-14T06:00:00.000Z')); // a Sunday, closed market
    const boundaryMs = sessionBoundaryMs();
    // September tick, no ltp_written_at at all (pre-fix shape) — exactly
    // the GOLD27FEBFUT incident: months-old price served as current.
    const septemberTs = Date.parse('2026-09-05T10:00:00.000Z');
    const snap = {
      ltp: 161600,
      ltp_ts: septemberTs,
      close: 125000,
      touched_at: septemberTs,
    };
    const out = hydrateBackCompatBlankMirror(snap, boundaryMs);
    expect(out.ltp).toBeUndefined();
    expect(out.ltp_ts).toBe(0);
  });

  it('does NOT blank a pre-Fix-B ltp whose ltp_ts is WITHIN the current trading session (back-compat: loaded minutes before the fix shipped, genuinely current)', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-11T10:00:00.000Z')); // a real trading day, mid-session
    const boundaryMs = sessionBoundaryMs();
    const withinSessionTs = boundaryMs + 60_000; // 1 minute into today's session
    const snap = {
      ltp: 125630,
      ltp_ts: withinSessionTs,
      close: 124000,
      touched_at: withinSessionTs,
    };
    const out = hydrateBackCompatBlankMirror(snap, boundaryMs);
    expect(out.ltp).toBe(125630);
    expect(out.ltp_ts).toBe(withinSessionTs);
  });

  it('is a no-op when ltp_written_at IS present (Fix B\'s own branch owns that case, not this one)', () => {
    const boundaryMs = Date.parse('2026-12-14T00:00:00.000Z');
    const snap = {
      ltp: 100,
      ltp_ts: boundaryMs - 1000, // prior session, but ltp_written_at present
      ltp_written_at: Date.now(),
    };
    const out = hydrateBackCompatBlankMirror(snap, boundaryMs);
    expect(out.ltp).toBe(100);
    expect(out.ltp_ts).toBe(boundaryMs - 1000);
  });

  it('is a no-op when ltp_ts itself is 0/absent (unknown age — never treated as stale)', () => {
    const boundaryMs = Date.parse('2026-12-14T00:00:00.000Z');
    const snap = { ltp: 100, ltp_ts: 0 };
    const out = hydrateBackCompatBlankMirror(snap, boundaryMs);
    expect(out.ltp).toBe(100);
  });
});

describe('symbolStore.svelte.js — _hydrate() wires the back-compat (no ltp_written_at) session-boundary blank (real file)', () => {
  const src = symbolStoreSrc;

  it('_hydrate() contains the else-if branch gated on _ltpWrittenAt === 0 using sessionBoundaryMs()', () => {
    const idx = src.indexOf('function _hydrate()');
    const end = src.indexOf('})();', idx);
    const block = src.slice(idx, end);
    expect(block).toMatch(/else if \(_ltpWrittenAt === 0\)/);
    expect(block).toContain('sessionBoundaryMs()');
    // Must run before the day_change recompute, same ordering requirement
    // as Fix B's own branch.
    const branchIdx = block.indexOf('else if (_ltpWrittenAt === 0)');
    const recomputeIdx = block.indexOf('recomputeDayChange(');
    expect(branchIdx).toBeGreaterThan(-1);
    expect(recomputeIdx).toBeGreaterThan(branchIdx);
  });
});
