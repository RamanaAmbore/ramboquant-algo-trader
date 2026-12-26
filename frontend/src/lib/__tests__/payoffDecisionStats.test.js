import { describe, it, expect } from 'vitest';
import {
  expectedMove, sigmaBand, beDistance, fmtBeDist, captureLevels, fmtMaxPl, fmtPop, decisionRows, maxPlRow, shiftDecisionByOffset, decisionWithOffset, curveBreakevens,
} from '$lib/payoff/payoffDecisionStats.js';

const fmt = (n) => `₹${n}`;

describe('expectedMove', () => {
  it('is spot*iv*sqrt(dte/365)', () => {
    expect(expectedMove(20000, 0.3, 365)).toBeCloseTo(6000, 6);
    expect(expectedMove(20000, 0.3, 30)).toBeCloseTo(20000 * 0.3 * Math.sqrt(30 / 365), 6);
  });
  it.each([[null, 0.3, 30], [20000, null, 30], [20000, 0.3, null], [20000, 0, 30], [20000, 0.3, 0], [0, 0.3, 30], [NaN, 0.3, 30]])(
    'null for unusable input %s/%s/%s', (s, v, d) => { expect(expectedMove(s, v, d)).toBeNull(); });
});

describe('sigmaBand', () => {
  it('returns 1σ and 2σ edges around spot', () => {
    const m = expectedMove(20000, 0.3, 30);
    const b = sigmaBand({ spot: 20000, iv: 0.3, dte: 30, sMin: 10000, sMax: 30000 });
    expect(b.one[0]).toBeCloseTo(20000 - m, 6);
    expect(b.one[1]).toBeCloseTo(20000 + m, 6);
    expect(b.two[1]).toBeCloseTo(20000 + 2 * m, 6);
  });
  it('clamps to the visible domain', () => {
    const b = sigmaBand({ spot: 20000, iv: 0.3, dte: 30, sMin: 19500, sMax: 20500 });
    expect(b.one).toEqual([19500, 20500]);
    expect(b.two).toEqual([19500, 20500]);
  });
  it('null when move unknown or domain inverted / disjoint', () => {
    expect(sigmaBand({ spot: 20000, iv: null, dte: 30, sMin: 0, sMax: 1 })).toBeNull();
    expect(sigmaBand({ spot: 20000, iv: 0.3, dte: 30, sMin: 5, sMax: 5 })).toBeNull();
    expect(sigmaBand({ spot: 20000, iv: 0.3, dte: 30, sMin: 100, sMax: 200 })).toBeNull();
  });
});

describe('beDistance / fmtBeDist', () => {
  it('picks the nearest breakeven, signed pct and σ', () => {
    const d = beDistance({ breakevens: [19000, 20400], spot: 20000, iv: 0.3, dte: 30 });
    expect(d.be).toBe(20400);
    expect(d.pct).toBeCloseTo(2, 6);
    expect(d.sigmas).toBeCloseTo(400 / expectedMove(20000, 0.3, 30), 6);
    expect(fmtBeDist(d)).toMatch(/^\+2\.0% · 0\.2σ$/);
  });
  it('below spot shows a minus sign, unsigned σ', () => {
    const d = beDistance({ breakevens: [19000], spot: 20000, iv: 0.3, dte: 30 });
    expect(fmtBeDist(d)).toMatch(/^−5\.0% · 0\.6σ$/);
  });
  it('σ omitted when IV/DTE unknown; null when no BE or spot', () => {
    expect(fmtBeDist(beDistance({ breakevens: [20400], spot: 20000, iv: null, dte: null }))).toBe('+2.0%');
    expect(beDistance({ breakevens: [], spot: 20000, iv: 0.3, dte: 30 })).toBeNull();
    expect(beDistance({ breakevens: undefined, spot: 20000, iv: 0.3, dte: 30 })).toBeNull();
    expect(beDistance({ breakevens: [1], spot: null, iv: 0.3, dte: 30 })).toBeNull();
    expect(fmtBeDist(null)).toBe('—');
  });
  it('ignores non-finite breakevens', () => {
    expect(beDistance({ breakevens: [NaN, null, 20100], spot: 20000, iv: 0.3, dte: 30 }).be).toBe(20100);
  });
});

describe('captureLevels', () => {
  it('50% and 90% of max profit', () => {
    expect(captureLevels({ maxProfit: 8000, ev: 100 })).toEqual([
      { frac: 0.5, value: 4000, base: 'max' }, { frac: 0.9, value: 7200, base: 'max' }]);
  });
  it('falls back to positive EV when profit is unbounded (null)', () => {
    expect(captureLevels({ maxProfit: null, ev: 1000 }).map((l) => l.base)).toEqual(['ev', 'ev']);
  });
  it('no levels when nothing positive is known; never a 0 level', () => {
    expect(captureLevels({ maxProfit: null, ev: null })).toEqual([]);
    expect(captureLevels({ maxProfit: -5, ev: -1 })).toEqual([]);
    expect(captureLevels({ maxProfit: 0, ev: 0 })).toEqual([]);
  });
});

describe('formatters', () => {
  it('fmtMaxPl shows only the max-profit side; unavailable is — never 0', () => {
    expect(fmtMaxPl(8000, -3000, fmt)).toBe('+₹8000');
    expect(fmtMaxPl(-311000, -400000, fmt)).toBe('−₹311000');  // best case is a loss: never "+"
    expect(fmtMaxPl(null, -3000, fmt)).toBe('—');
    expect(fmtMaxPl(8000, undefined, fmt)).toBe('+₹8000');
    expect(fmtMaxPl(NaN, null, fmt)).toBe('—');
  });
  it('fmtPop', () => {
    expect(fmtPop(0.62)).toBe('62%');
    expect(fmtPop(0)).toBe('0%');
    expect(fmtPop(null)).toBe('—');
    expect(fmtPop(undefined)).toBe('—');
  });
});

describe('decisionRows', () => {
  const base = { decision: { maxProfit: 8000, maxLoss: -3000, pop: 0.62, ev: 450 }, breakevens: [20400], spot: 20000, iv: 0.3, dte: 30 };
  it('Max P&L, BE dist, POP in order with hints', () => {
    const r = decisionRows(base, fmt);
    expect(r.map((x) => x.key)).toEqual(['maxpl', 'bedist', 'pop']);
    expect(r.every((x) => x.hint.length > 10)).toBe(true);
    expect(r[0].value).toMatch(/^\+/);
    expect(r[2].value).toBe('62%');
  });
  it('no Max P&L row when profit is unbounded or missing (never a fabricated 0)', () => {
    for (const maxProfit of [null, undefined, NaN]) {
      expect(decisionRows({ ...base, decision: { ...base.decision, maxProfit } }, fmt).map((x) => x.key)).toEqual(['bedist', 'pop']);
    }
  });
  it('empty without decision or spot', () => {
    expect(decisionRows({ ...base, decision: null }, fmt)).toEqual([]);
    expect(decisionRows({ ...base, spot: null }, fmt)).toEqual([]);
  });
  it('null fields render — rather than 0', () => {
    const r = decisionRows({ ...base, decision: { maxProfit: null, maxLoss: null, pop: null, ev: null }, breakevens: [] }, fmt);
    expect(r.map((x) => x.value)).toEqual(['—', '—']);
  });
});

describe('maxPlRow', () => {
  it('profit side only, with hint', () => {
    const r = maxPlRow({ maxProfit: 8000, maxLoss: -3000 }, fmt);
    expect(r.key).toBe('maxpl');
    expect(r.label).toBe('Max P&L');
    expect(r.value).toBe('+₹8000');
    expect(r.hint.length).toBeGreaterThan(10);
  });
  it('null when unbounded / unavailable, never 0', () => {
    expect(maxPlRow({ maxProfit: null, maxLoss: -1 }, fmt)).toBeNull();
    expect(maxPlRow(null, fmt)).toBeNull();
    expect(maxPlRow({ maxProfit: NaN }, fmt)).toBeNull();
  });
});

describe('shiftDecisionByOffset (issue #53)', () => {
  const d = { maxProfit: 8000, maxLoss: -3000, pop: 0.62, ev: 450 };
  it('shifts finite maxProfit/maxLoss/ev by the expiry offset, pop untouched', () => {
    expect(shiftDecisionByOffset(d, 600)).toEqual({ maxProfit: 8600, maxLoss: -2400, pop: 0.62, ev: 1050 });
    expect(shiftDecisionByOffset(d, -1000)).toEqual({ maxProfit: 7000, maxLoss: -4000, pop: 0.62, ev: -550 });
  });
  it('is identity for 0 / null / non-finite offset', () => {
    expect(shiftDecisionByOffset(d, 0)).toBe(d);
    expect(shiftDecisionByOffset(d, null)).toBe(d);
    expect(shiftDecisionByOffset(d, NaN)).toBe(d);
  });
  it('keeps null / unbounded sides as they are', () => {
    const r = shiftDecisionByOffset({ maxProfit: null, maxLoss: -Infinity, pop: null, ev: undefined }, 500);
    expect(r.maxProfit).toBeNull();
    expect(r.maxLoss).toBe(-Infinity);
    expect(r.ev).toBeUndefined();
  });
  it('null decision passes through; capture levels and Max P&L row follow the shift', () => {
    expect(shiftDecisionByOffset(null, 5)).toBeNull();
    const s = shiftDecisionByOffset(d, 600);
    expect(captureLevels({ maxProfit: s.maxProfit, ev: s.ev })[0].value).toBeCloseTo(4300, 6);
    expect(maxPlRow(s, fmt).value).toBe('+₹8600');
  });
});

describe('decisionWithOffset', () => {
  const base = { maxProfit: 100, maxLoss: -50, pop: 0.4, ev: 10 };
  const curve = [{ spot: 1, expiry_value: -20 }, { spot: 2, expiry_value: 100 }];
  it('shifts and recomputes POP on the shifted curve', () => {
    const seen = [];
    const r = decisionWithOffset(base, 30, curve, 1, 73, 0.2, (c, S, T, sg) => { seen.push([c[0].expiry_value, T]); return 0.7; });
    expect(r).toEqual({ maxProfit: 130, maxLoss: -20, pop: 0.7, ev: 40, breakevens: [] });
    expect(seen[0][0]).toBe(10);
    expect(seen[0][1]).toBeCloseTo(0.2, 9);
  });
  it('keeps base pop when prereqs missing; base untouched at zero offset', () => {
    expect(decisionWithOffset(base, 30, curve, 0, 73, 0.2, () => 0.7).pop).toBe(0.4);
    expect(decisionWithOffset(base, 0, curve, 1, 73, 0.2, () => 0.7)).toBe(base);
  });
  it('recomputes breakevens from the shifted curve (zero crossings), not offset-translated x values', () => {
    const c = [{ spot: 100, expiry_value: -80 }, { spot: 200, expiry_value: 120 }, { spot: 300, expiry_value: -40 }];
    const r = decisionWithOffset({ ...base, breakevens: [140, 270] }, 20, c, 0, 0, 0, () => 0.7);
    // shifted: -60, 140, -20 -> crossings at 100+100*60/200=130 and 200+100*140/160=287.5
    expect(r.breakevens[0]).toBeCloseTo(130, 6);
    expect(r.breakevens[1]).toBeCloseTo(287.5, 6);
  });
});

describe('curveBreakevens', () => {
  it('linear zero crossings of expiry_value + offset', () => {
    expect(curveBreakevens([{ spot: 1, expiry_value: -10 }, { spot: 3, expiry_value: 10 }], 0)).toEqual([2]);
    expect(curveBreakevens([{ spot: 1, expiry_value: 5 }], 0)).toEqual([]);
  });
});

describe('maxPlRow tone', () => {
  const f = (n) => `₹${n}`;
  it('colours by sign: positive, negative, zero', () => {
    expect(maxPlRow({ maxProfit: 5 }, f).tone).toBe('ps-pos');
    expect(maxPlRow({ maxProfit: -5 }, f).tone).toBe('ps-neg');
    expect(maxPlRow({ maxProfit: 0 }, f).tone).toBe('ps-flat');
  });
});
