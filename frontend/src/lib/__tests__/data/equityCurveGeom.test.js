/**
 * equityCurveGeom.test.js
 *
 * Sprint 29 — pure-function coverage for EquityCurve.svelte's new
 * `points` (tick_index/value) rendering path. Mirrors the pure-
 * computation testing convention this repo already uses for chart-
 * adjacent logic (pulseUnified.test.js / pulseColumns.test.js) rather
 * than mounting the component — these functions have no DOM/Svelte
 * dependency at all.
 *
 * Five quality dimensions:
 *  1. SSOT   — every function here is the SAME one EquityCurve.svelte
 *              calls for its `points` branch; no parallel copy exists.
 *  2. Perf   — pure unit tests, sub-millisecond, no DOM/network.
 *  3. Stale  — none of this touches/duplicates the existing `ticks`
 *              (timestamp) math; see equityCurvePointsMode.test.js for
 *              the dedicated regression proof that path is unchanged.
 *  4. Reuse  — mirrors (not duplicates) the ticks-path domain/pad
 *              rules documented in each function's own docstring.
 *  5. UX     — covers the real degenerate shapes a completed session
 *              can produce: a single tick, zero ticks, a flat (all-
 *              zero) series, and a narrow index range whose 4 evenly
 *              spaced labels would otherwise repeat.
 */

import { describe, it, expect } from 'vitest';
import {
  buildIndexSamples, indexXDomain, valueYDomain, buildLinePath,
  buildFilledAreaPath, buildYTicksFromDomain, buildIndexXLabels,
  nearestIndexSample,
} from '../../data/equityCurveGeom.js';

describe('buildIndexSamples', () => {
  it('normalizes well-formed [idx, value] pairs', () => {
    expect(buildIndexSamples([[0, 100], [5, -50], [12, 0]])).toEqual([
      { idx: 0, pnl: 100 }, { idx: 5, pnl: -50 }, { idx: 12, pnl: 0 },
    ]);
  });

  it('returns [] for null/undefined/[] input', () => {
    expect(buildIndexSamples(null)).toEqual([]);
    expect(buildIndexSamples(undefined)).toEqual([]);
    expect(buildIndexSamples([])).toEqual([]);
  });

  it('drops malformed entries without throwing', () => {
    // Deliberately mixed/malformed shapes — the function's own job is
    // to tolerate exactly this, so the array is typed `any[]` rather
    // than fighting svelte-check's inferred tuple type.
    const points = /** @type {any[]} */ ([
      [0, 100],
      null,
      [1],
      ['x', 'y'],
      [2, NaN],
      [3, 50],
    ]);
    expect(buildIndexSamples(points)).toEqual([
      { idx: 0, pnl: 100 }, { idx: 3, pnl: 50 },
    ]);
  });
});

describe('indexXDomain', () => {
  it('returns null for zero samples', () => {
    expect(indexXDomain([])).toBeNull();
  });

  it('returns the real [min, max] index range for 2+ samples', () => {
    const samples = [{ idx: 2, pnl: 1 }, { idx: 40, pnl: 2 }, { idx: 18, pnl: 3 }];
    expect(indexXDomain(samples)).toEqual({ lo: 2, hi: 40 });
  });

  it('pads a single/degenerate index by ±0.5 (never the ticks-path ±500ms)', () => {
    const samples = [{ idx: 7, pnl: 10 }];
    expect(indexXDomain(samples)).toEqual({ lo: 6.5, hi: 7.5 });
  });

  it('pads when every sample shares the same index', () => {
    const samples = [{ idx: 7, pnl: 10 }, { idx: 7, pnl: 20 }];
    expect(indexXDomain(samples)).toEqual({ lo: 6.5, hi: 7.5 });
  });
});

describe('valueYDomain', () => {
  it('defaults to [-1, 1] for zero samples', () => {
    expect(valueYDomain([])).toEqual({ lo: -1, hi: 1 });
  });

  it('always includes 0, padded by 10% of range', () => {
    const samples = [{ idx: 0, pnl: 100 }, { idx: 1, pnl: -50 }];
    // range = 150, pad = 15
    expect(valueYDomain(samples)).toEqual({ lo: -65, hi: 115 });
  });

  it('a flat all-zero series pads by the floor of 1', () => {
    const samples = [{ idx: 0, pnl: 0 }, { idx: 1, pnl: 0 }];
    expect(valueYDomain(samples)).toEqual({ lo: -1, hi: 1 });
  });

  it('an all-positive series still anchors the low end at 0', () => {
    const samples = [{ idx: 0, pnl: 10 }, { idx: 1, pnl: 50 }];
    // range = 50, pad = 5
    expect(valueYDomain(samples)).toEqual({ lo: -5, hi: 55 });
  });
});

describe('buildLinePath / buildFilledAreaPath', () => {
  const xOf = (v) => v * 10;
  const yOf = (v) => 100 - v;

  it('returns "" for zero samples', () => {
    expect(buildLinePath([], xOf, yOf)).toBe('');
    expect(buildFilledAreaPath([], xOf, yOf)).toBe('');
  });

  it('builds an M-then-L path for 2+ samples, in order', () => {
    const samples = [{ idx: 0, pnl: 10 }, { idx: 3, pnl: 20 }];
    expect(buildLinePath(samples, xOf, yOf)).toBe('M0.00,90.00 L30.00,80.00');
  });

  it('a single sample is a lone M with no L segment', () => {
    const samples = [{ idx: 5, pnl: 10 }];
    expect(buildLinePath(samples, xOf, yOf)).toBe('M50.00,90.00');
  });

  it('filled area closes back to zero at the last sample\'s own x', () => {
    const samples = [{ idx: 0, pnl: 10 }, { idx: 3, pnl: -5 }];
    // zeroY = yOf(0) = 100
    expect(buildFilledAreaPath(samples, xOf, yOf)).toBe(
      'M0.00,100.00 L0.00,90.00 L30.00,105.00 L30.00,100.00 Z'
    );
  });
});

describe('buildYTicksFromDomain', () => {
  it('returns [] when hasData is false', () => {
    expect(buildYTicksFromDomain({ lo: -1, hi: 1 }, false)).toEqual([]);
  });

  it('returns 5 evenly spaced ticks including 0 when the domain already lands on it', () => {
    const out = buildYTicksFromDomain({ lo: -10, hi: 10 }, true);
    expect(out).toEqual([-10, -5, 0, 5, 10]);
  });

  it('forces an extra 0 tick when the even split would otherwise skip it', () => {
    const out = buildYTicksFromDomain({ lo: -4, hi: 16 }, true);
    // step = 5 → [-4, 1, 6, 11, 16], none within |step*0.05|=0.25 of 0
    expect(out).toContain(0);
    expect(out).toEqual([-4, 0, 1, 6, 11, 16]);
  });
});

describe('buildIndexXLabels', () => {
  const xOf = (v) => v * 2;

  it('returns [] when xDomain is null', () => {
    expect(buildIndexXLabels(null, xOf)).toEqual([]);
  });

  it('builds 4 evenly spaced "Tick N" labels across a wide range', () => {
    const domain = { lo: 0, hi: 90 };
    const out = buildIndexXLabels(domain, xOf);
    expect(out.map((l) => l.label)).toEqual(['Tick 0', 'Tick 30', 'Tick 60', 'Tick 90']);
    expect(out[0].x).toBe(0);
    expect(out[3].x).toBe(180);
  });

  it('collapses adjacent duplicate labels on a narrow index range', () => {
    // lo=0, hi=2 -> raw samples at 0, 0.667, 1.333, 2 -> rounded 0,1,1,2
    const domain = { lo: 0, hi: 2 };
    const out = buildIndexXLabels(domain, xOf);
    expect(out.map((l) => l.label)).toEqual(['Tick 0', 'Tick 1', 'Tick 2']);
  });
});

describe('nearestIndexSample', () => {
  it('returns null for an empty sample set', () => {
    expect(nearestIndexSample([], 5)).toBeNull();
  });

  it('returns the closest sample by index distance', () => {
    const samples = [{ idx: 0, pnl: 1 }, { idx: 10, pnl: 2 }, { idx: 25, pnl: 3 }];
    expect(nearestIndexSample(samples, 9)).toEqual({ idx: 10, pnl: 2 });
    expect(nearestIndexSample(samples, 4)).toEqual({ idx: 0, pnl: 1 });
  });

  it('ties break toward the first-encountered (lower-index) sample', () => {
    const samples = [{ idx: 0, pnl: 1 }, { idx: 10, pnl: 2 }];
    expect(nearestIndexSample(samples, 5)).toEqual({ idx: 0, pnl: 1 });
  });
});
