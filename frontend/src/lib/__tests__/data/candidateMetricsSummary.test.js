import { describe, it, expect } from 'vitest';
import { dayChangePct } from '$lib/data/nav.js';
import {
  summarizeEnabledCandidates,
  sumEnabledDayPnl,
  sumEnabledDayPnlPct,
  sumEnabledModelDayPnl,
  sumEnabledCostBasis,
} from '$lib/data/candidateMetricsSummary.js';

// ── Test doubles for the page's own leg accessors ───────────────────────
// `_candDayPnl`/`modelDayPnlContribution` are pure functions of the leg's
// own fields in the real page; stand-ins here so this module can be tested
// with zero dependency on dashboard-style broker-row shapes.
function dayPnlFor(c) { return Number(c?._dayPnl) || 0; }
function modelDayPnlFor(c) {
  const v = c?._model;
  return typeof v === 'number' && Number.isFinite(v) ? v : null;
}
function isLegEnabled(c) { return c?._enabled !== false; }

// ── Oracles ──────────────────────────────────────────────────────────────
// Verbatim reproductions of derivatives/+page.svelte's PRE-consolidation
// independent loop bodies for candidatesDayPnl / candidatesDayPnlPct /
// candidatesModelDayPnl / candidatesExpCostBasis.

function oracleCandidatesDayPnl(candidates, includeHoldings, fallback) {
  let s = 0;
  let hasLegs = false;
  for (const c of candidates) {
    if (!isLegEnabled(c)) continue;
    if (!includeHoldings && c.kind === 'eq') continue;
    hasLegs = true;
    s += dayPnlFor(c);
  }
  return hasLegs ? s : fallback;
}

function oracleCandidatesDayPnlPct(candidates, includeHoldings, fallback) {
  let daySum = 0, mvSum = 0;
  let hasLegs = false;
  for (const c of candidates) {
    if (!isLegEnabled(c)) continue;
    if (!includeHoldings && c.kind === 'eq') continue;
    hasLegs = true;
    daySum += dayPnlFor(c);
    const prevClose = Number(c?.prev_close) || 0;
    const qty = Number(c?.qty) || 0;
    mvSum += Math.abs(prevClose * qty);
  }
  return hasLegs ? dayChangePct(daySum, mvSum) : fallback;
}

function oracleCandidatesModelDayPnl(candidates, includeHoldings, fallback) {
  let s = /** @type {number|null} */ (null);
  let hasLegs = false;
  for (const c of candidates) {
    if (!isLegEnabled(c)) continue;
    if (!includeHoldings && c.kind === 'eq') continue;
    hasLegs = true;
    const v = modelDayPnlFor(c);
    if (typeof v === 'number' && Number.isFinite(v)) s = (s ?? 0) + v;
    // 2026-12-16: an open F&O leg with no model value hides the whole total.
    else if ((c?.kind === 'opt' || c?.kind === 'fut') && (Number(c?.qty) || 0) !== 0) return null;
  }
  return hasLegs ? s : fallback;
}

function oracleCandidatesExpCostBasis(candidates, includeHoldings, fallback) {
  let basisSum = 0;
  let hasLegs = false;
  for (const c of candidates) {
    if (!isLegEnabled(c)) continue;
    if (!includeHoldings && c.kind === 'eq') continue;
    hasLegs = true;
    const avgCost = Number(c?.avg_cost) || 0;
    const qty = Number(c?.qty) || 0;
    basisSum += Math.abs(avgCost * qty);
  }
  return hasLegs ? basisSum : fallback;
}

// ── Fixtures ─────────────────────────────────────────────────────────────

const CANDIDATES = [
  { kind: 'opt', account: 'ZG0790', _dayPnl: 1200, prev_close: 50, qty: 10, avg_cost: 45, _model: 1000 },
  { kind: 'fut', account: 'ZJ6294', _dayPnl: -300, prev_close: 24500, qty: -50, avg_cost: 24600, _model: null },
  { kind: 'eq',  account: 'ZG0790', _dayPnl: 75,   prev_close: 100, qty: 1, avg_cost: 90, _model: null },
  // disabled leg (checkbox unchecked) — must never contribute to any sum.
  { kind: 'opt', account: 'ZG0790', _dayPnl: 99999, prev_close: 10, qty: 10, avg_cost: 9, _model: 99999, _enabled: false },
  // leg with a non-finite model contribution — must be skipped by the
  // model sum but still counted toward dayPnl/costBasis.
  { kind: 'opt', account: 'ZJ6294', _dayPnl: 40, prev_close: 20, qty: 2, avg_cost: 18, _model: NaN },
];

describe('summarizeEnabledCandidates', () => {
  it('filters out disabled legs', () => {
    const rows = summarizeEnabledCandidates(CANDIDATES, {
      isLegEnabled, includeHoldings: true, dayPnlFor, modelDayPnlFor,
    });
    expect(rows).toHaveLength(4); // all except the disabled one
  });

  it('excludes eq legs when includeHoldings is false', () => {
    const rows = summarizeEnabledCandidates(CANDIDATES, {
      isLegEnabled, includeHoldings: false, dayPnlFor, modelDayPnlFor,
    });
    expect(rows).toHaveLength(3); // excludes both the eq row and the disabled row
  });

  it('includes eq legs when includeHoldings is true', () => {
    const rows = summarizeEnabledCandidates(CANDIDATES, {
      isLegEnabled, includeHoldings: true, dayPnlFor, modelDayPnlFor,
    });
    expect(rows.some((r) => r.dayPnl === 75)).toBe(true);
  });

  it('computes prevMvAbs/costBasisAbs correctly, including sign normalisation', () => {
    const rows = summarizeEnabledCandidates([CANDIDATES[1]], {
      isLegEnabled, includeHoldings: true, dayPnlFor, modelDayPnlFor,
    });
    // qty=-50, prev_close=24500, avg_cost=24600 -> |negative| = positive
    expect(rows[0].prevMvAbs).toBe(24500 * 50);
    expect(rows[0].costBasisAbs).toBe(24600 * 50);
  });

  it('preserves a non-finite model contribution as-is (not coerced to 0) via the caller-supplied accessor', () => {
    const rows = summarizeEnabledCandidates([CANDIDATES[4]], {
      isLegEnabled, includeHoldings: true, dayPnlFor, modelDayPnlFor,
    });
    expect(rows[0].model).toBeNull(); // modelDayPnlFor stand-in maps NaN -> null
  });

  it('handles empty/null candidates array', () => {
    expect(summarizeEnabledCandidates([], { isLegEnabled, includeHoldings: true, dayPnlFor, modelDayPnlFor })).toEqual([]);
    expect(summarizeEnabledCandidates(null, { isLegEnabled, includeHoldings: true, dayPnlFor, modelDayPnlFor })).toEqual([]);
  });
});

describe('consolidation parity — sumEnabled* reducers match the old 4 independent loops', () => {
  for (const includeHoldings of [true, false]) {
    it(`candidatesDayPnl — includeHoldings=${includeHoldings}`, () => {
      const rows = summarizeEnabledCandidates(CANDIDATES, { isLegEnabled, includeHoldings, dayPnlFor, modelDayPnlFor });
      const next = sumEnabledDayPnl(rows, -7777);
      const oracle = oracleCandidatesDayPnl(CANDIDATES, includeHoldings, -7777);
      expect(next).toBeCloseTo(oracle, 9);
    });

    it(`candidatesDayPnlPct — includeHoldings=${includeHoldings}`, () => {
      const rows = summarizeEnabledCandidates(CANDIDATES, { isLegEnabled, includeHoldings, dayPnlFor, modelDayPnlFor });
      const next = sumEnabledDayPnlPct(rows, dayChangePct, -7777);
      const oracle = oracleCandidatesDayPnlPct(CANDIDATES, includeHoldings, -7777);
      expect(next).toBeCloseTo(oracle, 9);
    });

    it(`candidatesModelDayPnl — includeHoldings=${includeHoldings}`, () => {
      const rows = summarizeEnabledCandidates(CANDIDATES, { isLegEnabled, includeHoldings, dayPnlFor, modelDayPnlFor });
      const next = sumEnabledModelDayPnl(rows, -7777);
      const oracle = oracleCandidatesModelDayPnl(CANDIDATES, includeHoldings, -7777);
      expect(next).toBeCloseTo(oracle, 9);
    });

    it(`candidatesExpCostBasis — includeHoldings=${includeHoldings}`, () => {
      const rows = summarizeEnabledCandidates(CANDIDATES, { isLegEnabled, includeHoldings, dayPnlFor, modelDayPnlFor });
      const next = sumEnabledCostBasis(rows, -7777);
      const oracle = oracleCandidatesExpCostBasis(CANDIDATES, includeHoldings, -7777);
      expect(next).toBeCloseTo(oracle, 9);
    });
  }

  it('empty candidate basket — every reducer falls back to the sticky "last" value', () => {
    const rows = summarizeEnabledCandidates([], { isLegEnabled, includeHoldings: true, dayPnlFor, modelDayPnlFor });
    expect(rows).toEqual([]);
    expect(sumEnabledDayPnl(rows, 123)).toBe(123);
    expect(sumEnabledDayPnlPct(rows, dayChangePct, 45)).toBe(45);
    expect(sumEnabledModelDayPnl(rows, null)).toBeNull();
    expect(sumEnabledCostBasis(rows, 999)).toBe(999);
  });

  it('model sum returns null (never a fabricated 0) when every contributing leg has a non-finite model value', () => {
    const noModelLegs = [
      { kind: 'opt', _dayPnl: 10, prev_close: 1, qty: 1, avg_cost: 1, _model: NaN },
      { kind: 'opt', _dayPnl: 20, prev_close: 1, qty: 1, avg_cost: 1, _model: undefined },
    ];
    const rows = summarizeEnabledCandidates(noModelLegs, { isLegEnabled, includeHoldings: true, dayPnlFor, modelDayPnlFor });
    expect(sumEnabledModelDayPnl(rows, -1)).toBeNull();
  });
});

// ── Strict model Day P&L (2026-12-15, Payoff overlay "Day Mdl P&L") ─────
import { modelDayPnlStrict, modelDayPnlContribution, baseDayPnlForPosition } from '$lib/data/nav.js';

describe('overlay uses modelDayPnlStrict — never falls back to actual Day P&L', () => {
  const fo = (sym, extra) => ({
    tradingsymbol: sym, kind: 'opt', qty: 1, avg_cost: 100, prev_close: 100,
    realised: 0, unrealised: 50, pnl: 50, prev_settlement_pnl: 0, ...extra,
  });
  const run = (cands, fn) => summarizeEnabledCandidates(cands, {
    isLegEnabled: () => true, includeHoldings: true,
    dayPnlFor: baseDayPnlForPosition, modelDayPnlFor: fn,
  });

  it('distinct Σ day vs Σ model when legs carry a real model value', () => {
    const rows = run([fo('NIFTY26DEC25000CE', { model_day_pnl: 12 }), fo('NIFTY26DEC25100CE', { model_day_pnl: -4 })], modelDayPnlStrict);
    expect(sumEnabledDayPnl(rows, null)).toBe(100);
    expect(sumEnabledModelDayPnl(rows, null)).toBe(8);
  });
  it('an open leg with no model value hides the total (null) — never a partial sum under the Day Mdl label, never substituted', () => {
    const rows = run([fo('NIFTY26DEC25000CE', { model_day_pnl: 12 }), fo('NIFTY26DEC25100CE', {})], modelDayPnlStrict);
    expect(sumEnabledModelDayPnl(rows, null)).toBeNull();
    // a FLAT leg with no value does not hide it
    const flat = { ...fo('NIFTY26DEC25200CE', {}), qty: 0 };
    expect(sumEnabledModelDayPnl(run([fo('NIFTY26DEC25000CE', { model_day_pnl: 12 }), flat], modelDayPnlStrict), null)).toBe(12);
    // the NavStrip variant still substitutes actual Day P&L (50) for the gapped leg
    const fb = run([fo('NIFTY26DEC25000CE', { model_day_pnl: 12 }), fo('NIFTY26DEC25100CE', {})], modelDayPnlContribution);
    expect(sumEnabledModelDayPnl(fb, null)).toBe(62);   // fallback variant (NavStrip-style) is complete
  });
  it('all legs null -> null (row hides), where the fallback variant would equal Day P&L', () => {
    const cands = [fo('NIFTY26DEC25000CE', {}), fo('NIFTY26DEC25100CE', {})];
    expect(sumEnabledModelDayPnl(run(cands, modelDayPnlStrict), null)).toBeNull();
    const dayRows = run(cands, modelDayPnlContribution);
    expect(sumEnabledModelDayPnl(dayRows, null)).toBe(sumEnabledDayPnl(dayRows, null));
  });
  it('equity-only basket -> null', () => {
    const eq = { tradingsymbol: 'RELIANCE', kind: 'eq', qty: 10, avg_cost: 1, prev_close: 1, pnl: 5 };
    expect(sumEnabledModelDayPnl(run([eq], modelDayPnlStrict), null)).toBeNull();
  });
  it('model_day_pnl of exactly 0 is a real value, not null', () => {
    const rows = run([fo('NIFTY26DEC25000CE', { model_day_pnl: 0 })], modelDayPnlStrict);
    expect(sumEnabledModelDayPnl(rows, null)).toBe(0);
  });
});
