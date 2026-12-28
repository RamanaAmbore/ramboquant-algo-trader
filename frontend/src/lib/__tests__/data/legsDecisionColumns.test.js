import { describe, it, expect, vi } from 'vitest';

vi.mock('$lib/data/instruments.js', () => ({
  getInstrument: (s) => (s === 'NIFTY26DEC25000CE' ? { x: '2026-12-31' } : null),
}));

import {
  legDteDays, legCloseCost, legThetaYield, distSigma, legDecisionMetrics,
  fmtSigma, fmtYield, legsDecisionSortSpecs, sumCloseCost,
} from '$lib/data/legsDecisionColumns.js';

const NOW = Date.UTC(2026, 11, 30, 10, 0); // 1 day before the 2026-12-31 15:30 IST cutoff
const opt = (o = {}) => ({ opt_type: 'CE', strike: 25000, iv: 0.2, greeks: { theta: -0.5 }, ...o });

describe('legDteDays', () => {
  it('counts days to the 15:30 IST cutoff of the expiry date', () => {
    expect(legDteDays('2026-12-31', NOW)).toBeCloseTo(1, 10);
    expect(legDteDays('2026-12-31', Date.UTC(2026, 11, 31, 22, 0))).toBeCloseTo(-0.5, 10);
  });
  it('is null on bad input', () => {
    expect(legDteDays(null, NOW)).toBeNull();
    expect(legDteDays('garbage', NOW)).toBeNull();
    expect(legDteDays('2026-12-31', NaN)).toBeNull();
  });
});

describe('legCloseCost (debit-positive, contracts basis, no extra lot factor)', () => {
  it('short = positive cost to buy back, long = negative (proceeds)', () => {
    expect(legCloseCost({ qty: -50 }, 2)).toBe(100);
    expect(legCloseCost({ qty: 50 }, 2)).toBe(-100);
  });
  it('is null for closed, zero/missing/non-positive ltp', () => {
    expect(legCloseCost({ qty: 0 }, 2)).toBeNull();
    expect(legCloseCost({ qty: -50 }, null)).toBeNull();
    expect(legCloseCost({ qty: -50 }, 0)).toBeNull();
    expect(legCloseCost({ qty: -50 }, undefined)).toBeNull();
    expect(legCloseCost(null, 2)).toBeNull();
  });
});

describe('legThetaYield (signed by side, % of option value per day)', () => {
  it('long pays decay (negative), short earns it (positive)', () => {
    expect(legThetaYield({ qty: 50 }, opt(), 10)).toBeCloseTo(-5, 10);
    expect(legThetaYield({ qty: -50 }, opt(), 10)).toBeCloseTo(5, 10);
  });
  it('is null for futures, missing theta/ltp, zero qty', () => {
    expect(legThetaYield({ qty: 50 }, opt({ opt_type: 'FUT' }), 10)).toBeNull();
    expect(legThetaYield({ qty: 50 }, opt({ greeks: {} }), 10)).toBeNull();
    expect(legThetaYield({ qty: 50 }, opt(), null)).toBeNull();
    expect(legThetaYield({ qty: 50 }, opt(), 0)).toBeNull();
    expect(legThetaYield({ qty: 0 }, opt(), 10)).toBeNull();
    expect(legThetaYield({ qty: 50 }, null, 10)).toBeNull();
  });
});

describe('distSigma — |S-K| / (S·iv·sqrt(dte/365))', () => {
  it('matches hand calculations', () => {
    // S=100 K=110 iv=0.2 dte=365 -> sd=20 -> 0.5σ, 10%
    const a = distSigma({ spot: 100, strike: 110, iv: 0.2, dte: 365, optType: 'CE' });
    expect(a.sigma).toBeCloseTo(0.5, 10);
    expect(a.pct).toBeCloseTo(10, 10);
    expect(a.otm).toBe(true);
    // dte=91.25 -> sqrt(0.25)=0.5 -> sd=10 -> 1σ
    expect(distSigma({ spot: 100, strike: 110, iv: 0.2, dte: 91.25, optType: 'CE' }).sigma).toBeCloseTo(1, 10);
  });
  it('flags ITM/OTM by side', () => {
    expect(distSigma({ spot: 100, strike: 90, iv: 0.2, dte: 30, optType: 'PE' }).otm).toBe(true);
    expect(distSigma({ spot: 100, strike: 90, iv: 0.2, dte: 30, optType: 'CE' }).otm).toBe(false);
  });
  it('is null for zero/negative dte, missing or non-positive inputs', () => {
    expect(distSigma({ spot: 100, strike: 110, iv: 0.2, dte: 0 })).toBeNull();
    expect(distSigma({ spot: 100, strike: 110, iv: 0.2, dte: -1 })).toBeNull();
    expect(distSigma({ spot: 0, strike: 110, iv: 0.2, dte: 5 })).toBeNull();
    expect(distSigma({ spot: 100, strike: 0, iv: 0.2, dte: 5 })).toBeNull();
    expect(distSigma({ spot: 100, strike: 110, iv: 0, dte: 5 })).toBeNull();
    expect(distSigma({ spot: undefined, strike: 110, iv: 0.2, dte: 5 })).toBeNull();
  });
});

describe('legDecisionMetrics', () => {
  const c = { symbol: 'NIFTY26DEC25000CE', qty: -50, underlying_ltp: 24000 };
  it('composes all three from the instruments expiry', () => {
    const m = legDecisionMetrics({ c, lg: opt(), ltp: 10, nowMs: NOW });
    expect(m.closeCost).toBe(500);
    expect(m.thetaYield).toBeCloseTo(5, 10);
    const sd = 24000 * 0.2 * Math.sqrt(1 / 365);
    expect(m.distSigma).toBeCloseTo(1000 / sd, 10);
    expect(m.distPct).toBeCloseTo((1000 / 24000) * 100, 10);
    expect(m.otm).toBe(true);
  });
  it('returns nulls (never 0) for a future leg with zeroed analytics', () => {
    const m = legDecisionMetrics({ c: { ...c, symbol: 'NIFTYDECFUT' }, lg: { opt_type: 'FUT', strike: 0, iv: 0, greeks: { theta: 0 } }, ltp: 10, nowMs: NOW });
    expect(m.thetaYield).toBeNull();
    expect(m.distSigma).toBeNull();
    expect(m.distPct).toBeNull();
  });
  it('is null on missing analytics / spot / null row', () => {
    expect(legDecisionMetrics({ c, lg: undefined, ltp: 10, nowMs: NOW }).distSigma).toBeNull();
    expect(legDecisionMetrics({ c: { ...c, underlying_ltp: undefined }, lg: opt(), ltp: 10, nowMs: NOW }).distSigma).toBeNull();
    expect(legDecisionMetrics({ c: null, lg: opt(), ltp: 10, nowMs: NOW }).closeCost).toBeNull();
  });
  it('is null for a leg at/after expiry', () => {
    const late = Date.UTC(2026, 11, 31, 12, 0);
    expect(legDecisionMetrics({ c, lg: opt(), ltp: 10, nowMs: late }).distSigma).toBeNull();
  });
});

describe('formatting, sort specs, totals', () => {
  it('formats null as an em dash', () => {
    expect(fmtSigma(null)).toBe('—');
    expect(fmtYield(undefined)).toBe('—');
    expect(fmtSigma(1.234)).toBe('1.23σ');
    expect(fmtYield(-2.1)).toBe('-2.10%');
  });
  it('sort accessors read exactly what the cells render', () => {
    const specs = legsDecisionSortSpecs(() => ({ lg: opt(), ltp: 10 }));
    expect(Object.keys(specs)).toEqual(['closeCost', 'thetaYield', 'distSigma']);
    expect(specs.closeCost.accessor({ qty: -50 })).toBe(500);
    expect(specs.thetaYield.accessor({ qty: 50 })).toBeCloseTo(-5, 10);
    expect(specs.distSigma.accessor({ qty: 50 })).toBeNull(); // no spot/expiry -> null, not 0
  });
  it('sumCloseCost never shows a partial sum', () => {
    const v = { a: 100, b: -40, c: null };
    expect(sumCloseCost(['a', 'b'], (k) => v[k])).toBe(60);
    expect(sumCloseCost(['a', 'c'], (k) => v[k])).toBeNull();
    expect(sumCloseCost([], (k) => v[k])).toBeNull();
  });
});

describe('legDteDays at the contract close (#140)', () => {
  it('a stock F&O leg runs to the F&O close, others to the cash close', () => {
    const at1530 = Date.UTC(2027, 0, 26, 10, 0, 0);
    expect(legDteDays('2027-01-26', at1530)).toBe(0);
    expect(legDteDays('2027-01-26', at1530, true)).toBeCloseTo(15 / 1440, 10);
  });
});

describe('legDecisionMetrics uses the contract close (#68)', () => {
  const lg = { opt_type: 'CE', strike: 6000, iv: 0.3 };
  const leg = (symbol, exchange) => ({ symbol, exchange, quantity: -100, qty: -100, underlying_ltp: 5900 });
  const at = (ist) => Date.parse(`2026-12-31T${ist}:00+05:30`);
  const sigma = (c, ist) => legDecisionMetrics({ c, lg, ltp: 40, nowMs: at(ist) }).distSigma;

  it('MCX leg still has time on expiry day until the DST-aware 23:55', () => {
    const c = leg('CRUDEOIL26DEC6000CE', 'MCX');
    expect(sigma(c, '18:00')).toBeGreaterThan(0);
    expect(sigma(c, '23:56')).toBeNull();
  });
  it('MCX agri leg stops at 17:00', () => {
    const c = leg('COTTON26DEC6000CE', 'MCX');
    expect(sigma(c, '16:59')).toBeGreaterThan(0);
    expect(sigma(c, '17:01')).toBeNull();
  });
  it('index leg stops at 15:30, stock leg at 15:45', () => {
    expect(sigma(leg('NIFTY26DEC6000CE', 'NFO'), '15:31')).toBeNull();
    expect(sigma(leg('RELIANCE26DEC6000CE', 'NFO'), '15:31')).toBeGreaterThan(0);
  });
});
