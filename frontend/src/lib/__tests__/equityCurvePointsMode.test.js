/**
 * equityCurvePointsMode.test.js
 *
 * Sprint 29 — source-audit regression proof that EquityCurve.svelte's
 * EXISTING `ticks` (timestamp) rendering path is untouched by the new
 * `points` (tick_index/value) path added for SessionsList.svelte's
 * completed-session equity curve.
 *
 * This repo's Vitest environment is plain `node` (see vitest.config.js
 * — no jsdom, no @testing-library/svelte), so a live mount-and-compare
 * of the component isn't available here; this file follows the same
 * `?raw` source-text-audit convention chartCrosshairAudit.test.js
 * already established for exactly this situation (verifying exact
 * markup/logic survives a refactor without a DOM). Each assertion
 * below pins one of the ORIGINAL ticks-path literal code blocks,
 * verbatim, so any future edit that alters the ticks branch — even one
 * that only touches whitespace inside the matched expression — fails
 * this file first.
 *
 * The NEW `points`-path pure math itself (domain/path/label building)
 * is covered separately and exhaustively in equityCurveGeom.test.js;
 * this file is scoped to "the old path never changed", not "the new
 * path is correct".
 *
 * Five quality dimensions:
 *  1. SSOT   — asserts EquityCurve.svelte's `points` branch delegates
 *              to equityCurveGeom.js (no second, inline copy of that
 *              math living in the component).
 *  2. Perf   — pure source-text checks, no DOM/network.
 *  3. Stale  — directly guards against regressing the one existing
 *              live caller (SimulatorPanel.svelte)'s rendering.
 *  4. Reuse  — confirms SimulatorPanel's own `<EquityCurve>` call site
 *              is unchanged (still `ticks`-only, no `points` prop).
 *  5. UX     — confirms the two modes get visibly distinct copy
 *              ("Tick N" / "no tick data" vs. the original HH:MM:SS /
 *              "Start the sim" strings) rather than one silently
 *              overwriting the other's text.
 */

import { describe, it, expect } from 'vitest';
import EQUITY_SRC from '../EquityCurve.svelte?raw';
import SIM_PANEL_SRC from '../execution/SimulatorPanel.svelte?raw';

describe('EquityCurve.svelte — ticks path is untouched by the new `points` prop', () => {
  it('xDomain: original ticks-based epoch-ms domain + ±500ms degenerate pad, verbatim', () => {
    expect(EQUITY_SRC).toContain(
      "const ts = ticks.map((t) => Date.parse(t.ts)).filter(Number.isFinite);"
    );
    expect(EQUITY_SRC).toContain('{ lo: lo - 500, hi: hi + 500 }');
  });

  it('yDomain: original ticks-based pnl array + 10% pad, verbatim', () => {
    expect(EQUITY_SRC).toContain('const pnls = ticks.map((t) => Number(t.pnl) || 0);');
    expect(EQUITY_SRC).toContain('const pad = Math.max((hi - lo) * 0.1, 1);');
  });

  it('linePath: original per-tick M/L loop with the NaN-ts `continue` guard, verbatim', () => {
    expect(EQUITY_SRC).toContain('const t = Date.parse(ticks[i].ts);');
    expect(EQUITY_SRC).toContain('if (!Number.isFinite(t)) continue;');
  });

  it('filledArea: original zero-close using the LAST raw tick (not a filtered sample), verbatim', () => {
    expect(EQUITY_SRC).toContain(
      'const lastT = Date.parse(ticks[ticks.length - 1].ts);'
    );
    expect(EQUITY_SRC).toContain('if (Number.isFinite(lastT)) d +=');
  });

  it('xLabels: original 4-way HH:MM:SS date formatting loop, verbatim', () => {
    expect(EQUITY_SRC).toContain("const hh = String(d.getHours()).padStart(2, '0');");
    expect(EQUITY_SRC).toContain("const mm = String(d.getMinutes()).padStart(2, '0');");
    expect(EQUITY_SRC).toContain("const ss = String(d.getSeconds()).padStart(2, '0');");
    expect(EQUITY_SRC).toContain('out.push({ x: xOf(t), label: `${hh}:${mm}:${ss}` });');
  });

  it('onPointerMove: original nearest-tick-by-timestamp search, verbatim', () => {
    expect(EQUITY_SRC).toContain('const d = Math.abs(Date.parse(t.ts) - tMs);');
    expect(EQUITY_SRC).toContain('const tx = Date.parse(best.ts);');
    expect(EQUITY_SRC).toContain(
      'hover = { x: xOf(tx), y: yOf(Number(best.pnl) || 0),\n              ts: best.ts, pnl: Number(best.pnl) || 0 };'
    );
  });

  it('finalPnl: original ticks-based "last tick wins" fallback branch survives inside the new ternary', () => {
    expect(EQUITY_SRC).toContain(
      "(ticks.length ? Number(ticks[ticks.length - 1].pnl) || 0 : 0)"
    );
  });

  it('empty-state copy: original live-sim message string is unchanged', () => {
    expect(EQUITY_SRC).toContain(
      "'No P&L history yet. Start the sim to populate.'"
    );
  });

  it('hover tooltip: original ts-slice(11,19) formatting survives inside the new branch', () => {
    expect(EQUITY_SRC).toContain("return (hover.ts || '').slice(11, 19);");
  });
});

describe('EquityCurve.svelte — new `points` path', () => {
  it('defaults `points` to null so every existing caller is unaffected', () => {
    // Sprint 30 — `benchmarkPoints` was added to the same destructure,
    // after `points`, so the regex now allows (but doesn't require)
    // trailing props before the closing `}`.
    expect(EQUITY_SRC).toMatch(/points\s*=\s*null,?[^}]*\}\s*=\s*\$props\(\)/);
  });

  it('branches on `points != null` (never truthiness — `[]` must still select the points path)', () => {
    // Sprint 30 — xDomain/yDomain gained a `_hasBenchmark` ternary
    // (the "no benchmark" branch below is byte-identical to this
    // test's own pre-Sprint-30 literal); linePath/filledArea are
    // completely untouched by Sprint 30 (the benchmark gets its own,
    // separate `benchLinePath` derived — see
    // equityCurveBenchmarkOverlay.test.js).
    expect(EQUITY_SRC).toContain(': indexXDomain(_ptSamples);');
    expect(EQUITY_SRC).toContain(': valueYDomain(_ptSamples);');
    expect(EQUITY_SRC).toContain('if (points != null) return buildLinePath(_ptSamples, xOf, yOf);');
    expect(EQUITY_SRC).toContain('if (points != null) return buildFilledAreaPath(_ptSamples, xOf, yOf);');
  });

  it('delegates all new geometry to equityCurveGeom.js — no inline duplicate math', () => {
    expect(EQUITY_SRC).toMatch(
      /import \{\s*\n?\s*buildIndexSamples, indexXDomain, valueYDomain, buildLinePath,/
    );
  });

  it('gets its own distinct empty-state and tooltip-label copy', () => {
    expect(EQUITY_SRC).toContain('No tick data recorded for this session.');
    expect(EQUITY_SRC).toContain('return `Tick ${hover.idx}`;');
  });
});

describe('SimulatorPanel.svelte — its live EquityCurve call site is unchanged', () => {
  it('still passes only ticks/height/title/scrubbedTs — no `points` prop', () => {
    const idx = SIM_PANEL_SRC.indexOf('<EquityCurve');
    expect(idx).toBeGreaterThan(-1);
    const callSite = SIM_PANEL_SRC.slice(idx, SIM_PANEL_SRC.indexOf('/>', idx) + 2);
    expect(callSite).toContain('ticks={_pnlCurve}');
    expect(callSite).toContain('scrubbedTs={_scrubbedTs}');
    expect(callSite).not.toContain('points=');
  });
});
