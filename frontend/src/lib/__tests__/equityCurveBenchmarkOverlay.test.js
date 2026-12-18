/**
 * equityCurveBenchmarkOverlay.test.js
 *
 * Sprint 30 — EquityCurve.svelte's new `benchmarkPoints` prop: an
 * optional second line overlaying the buy-and-hold comparison
 * (`summary.benchmark_curve`, backend/api/algo/mode_session_summary.py)
 * on top of the strategy's own equity curve.
 *
 * Same `?raw` source-text-audit convention equityCurvePointsMode.test.js
 * and chartCrosshairAudit.test.js already established — this repo's
 * Vitest has no jsdom/component-mount support (see those files' own
 * docstrings), so a pure source-text pin is the practical way to prove
 * both "the new overlay exists and is wired correctly" and "every
 * pre-Sprint-30 rendering path (ticks-mode, and a `points`-only call
 * with no benchmark) is untouched".
 *
 * Five quality dimensions:
 *  1. SSOT   — `benchLinePath` reuses the SAME `buildLinePath()`
 *              equityCurveGeom.js helper the strategy's own `points`
 *              branch uses; no second, duplicated line-building loop.
 *  2. Perf   — pure source-text checks, no DOM/network.
 *  3. Stale  — none of this touches/duplicates the ticks-path math, or
 *              the strategy-only elements (fill area, finalPnl chip,
 *              hover/crosshair/tooltip, `_hasData`).
 *  4. Reuse  — the x/y domain union reuses `indexXDomain()`/
 *              `valueYDomain()` directly on a concatenated samples
 *              array — no new domain-union helper was written.
 *  5. UX     — the benchmark line gets a visually distinct stroke
 *              (cyan, dashed) from the strategy line (amber, solid)
 *              and from the scrubber anchor (amber, dashed) — plus its
 *              own `eq-benchmark-path` class for Playwright, and a
 *              legend that appears ONLY when a benchmark is present.
 */

import { describe, it, expect } from 'vitest';
import EQUITY_SRC from '../EquityCurve.svelte?raw';
import SESSIONS_LIST_SRC from '../execution/SessionsList.svelte?raw';
import SIM_PANEL_SRC from '../execution/SimulatorPanel.svelte?raw';

describe('EquityCurve.svelte — benchmarkPoints prop (Sprint 30)', () => {
  it('defaults to null — every pre-Sprint-30 caller is unaffected', () => {
    expect(EQUITY_SRC).toMatch(/benchmarkPoints\s*=\s*null\s*\}\s*=\s*\$props\(\)/);
  });

  it('builds `_benchSamples` via the SAME `buildIndexSamples()` helper `points` uses', () => {
    expect(EQUITY_SRC).toContain(
      'const _benchSamples = $derived.by(() => buildIndexSamples(benchmarkPoints));'
    );
  });

  it('`_hasBenchmark` requires BOTH an active points-mode chart and a non-empty benchmark series', () => {
    expect(EQUITY_SRC).toContain(
      'const _hasBenchmark = $derived(points != null && _benchSamples.length > 0);'
    );
  });

  it('benchLinePath reuses buildLinePath() — no duplicated line-building loop', () => {
    const idx = EQUITY_SRC.indexOf('const benchLinePath');
    expect(idx).toBeGreaterThan(-1);
    const body = EQUITY_SRC.slice(idx, idx + 220);
    expect(body).toContain('if (!_hasBenchmark) return \'\';');
    expect(body).toContain('return buildLinePath(_benchSamples, xOf, yOf);');
  });

  it('domain union only activates when a benchmark is present — the no-benchmark branch is the exact pre-Sprint-30 call', () => {
    expect(EQUITY_SRC).toContain(
      '? indexXDomain([..._ptSamples, ..._benchSamples])\n        : indexXDomain(_ptSamples);'
    );
    expect(EQUITY_SRC).toContain(
      '? valueYDomain([..._ptSamples, ..._benchSamples])\n        : valueYDomain(_ptSamples);'
    );
  });

  it('strategy-only elements stay keyed to `points`/`ticks` alone, never `_hasBenchmark`', () => {
    // finalPnl, filledArea and hover/onPointerMove must not reference
    // `_hasBenchmark`/`_benchSamples` at all.
    const strategyOnlyBlocks = [
      EQUITY_SRC.slice(
        EQUITY_SRC.indexOf('const filledArea'),
        EQUITY_SRC.indexOf('// ── Y-axis ticks'),
      ),
      EQUITY_SRC.slice(
        EQUITY_SRC.indexOf('const finalPnl'),
        EQUITY_SRC.indexOf('const pnlClass'),
      ),
      EQUITY_SRC.slice(
        EQUITY_SRC.indexOf('function onPointerMove'),
        EQUITY_SRC.indexOf('function onPointerLeave'),
      ),
    ];
    for (const block of strategyOnlyBlocks) {
      expect(block).not.toMatch(/_hasBenchmark|_benchSamples/);
    }
  });

  it('the benchmark <path> is a distinct colour/dash from the strategy line AND the scrubber anchor', () => {
    const pathIdx = EQUITY_SRC.indexOf('class="eq-benchmark-path"');
    expect(pathIdx).toBeGreaterThan(-1);
    const block = EQUITY_SRC.slice(pathIdx - 220, pathIdx + 40);
    expect(block).toContain('stroke="var(--algo-cyan)"');
    expect(block).toContain('stroke-dasharray="6 3"');
    // Strategy line (just above): solid amber, no dasharray.
    const stratIdx = EQUITY_SRC.indexOf('<!-- Line -->');
    const stratBlock = EQUITY_SRC.slice(stratIdx, stratIdx + 220);
    expect(stratBlock).toContain('stroke="var(--algo-amber)"'); // was #fbbf24 (identical token value)
    expect(stratBlock).not.toContain('stroke-dasharray');
    // Scrubber anchor: amber dashed "4 3" — a DIFFERENT dash pattern
    // from the benchmark's "6 3", and a DIFFERENT colour family
    // (rgba amber vs. the cyan token) than the benchmark line.
    expect(EQUITY_SRC).toContain('stroke="var(--algo-amber-70)"'); // was rgba(251,191,36,0.7)
    expect(EQUITY_SRC).toContain('stroke-dasharray="4 3"');
  });

  it('the benchmark path is gated on `_hasBenchmark` — never rendered without it', () => {
    const idx = EQUITY_SRC.indexOf('class="eq-benchmark-path"');
    const guardWindow = EQUITY_SRC.slice(idx - 400, idx);
    expect(guardWindow).toContain('{#if _hasBenchmark}');
  });

  it('the legend only renders when `_hasBenchmark` is true, and names both series', () => {
    const idx = EQUITY_SRC.indexOf('class="eq-legend"');
    expect(idx).toBeGreaterThan(-1);
    const guardWindow = EQUITY_SRC.slice(idx - 320, idx);
    expect(guardWindow).toContain('{#if _hasBenchmark}');
    const legendBlock = EQUITY_SRC.slice(idx, idx + 400);
    expect(legendBlock).toContain('Strategy');
    expect(legendBlock).toContain('Buy &amp; Hold');
    expect(legendBlock).toContain('eq-swatch-strategy');
    expect(legendBlock).toContain('eq-swatch-benchmark');
  });
});

describe('EquityCurve.svelte — ticks path (SimulatorPanel) stays byte-identical under Sprint 30', () => {
  it('SimulatorPanel still passes no `benchmarkPoints` prop', () => {
    const idx = SIM_PANEL_SRC.indexOf('<EquityCurve');
    expect(idx).toBeGreaterThan(-1);
    const callSite = SIM_PANEL_SRC.slice(idx, SIM_PANEL_SRC.indexOf('/>', idx) + 2);
    expect(callSite).not.toContain('benchmarkPoints=');
    expect(callSite).not.toContain('points=');
  });

  it('the ticks-path xDomain/yDomain branches are completely untouched (no _hasBenchmark reference)', () => {
    const xIdx = EQUITY_SRC.indexOf('if (!ticks.length) return null;');
    const yIdx = EQUITY_SRC.indexOf('if (!ticks.length) return { lo: -1, hi: 1 };');
    expect(xIdx).toBeGreaterThan(-1);
    expect(yIdx).toBeGreaterThan(-1);
    // The ticks-path body (everything from each of those lines to the
    // next closing brace of the derived) never references the new
    // Sprint 30 symbols.
    expect(EQUITY_SRC.slice(xIdx, xIdx + 260)).not.toMatch(/_hasBenchmark|_benchSamples/);
    expect(EQUITY_SRC.slice(yIdx, yIdx + 260)).not.toMatch(/_hasBenchmark|_benchSamples/);
  });
});

describe('SessionsList.svelte — wires benchmark_curve into benchmarkPoints (Sprint 30)', () => {
  it('passes `benchmarkPoints={s.summary.benchmark_curve ?? []}` alongside `points`', () => {
    const idx = SESSIONS_LIST_SRC.indexOf('<EquityCurve');
    expect(idx).toBeGreaterThan(-1);
    const callSite = SESSIONS_LIST_SRC.slice(idx, SESSIONS_LIST_SRC.indexOf('/>', idx) + 2);
    expect(callSite).toContain('points={s.summary.equity_curve ?? []}');
    expect(callSite).toContain('benchmarkPoints={s.summary.benchmark_curve ?? []}');
  });
});
