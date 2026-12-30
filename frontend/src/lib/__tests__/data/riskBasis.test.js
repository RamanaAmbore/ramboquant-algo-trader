import { describe, it, expect } from 'vitest';
import { riskBasis, riskDrift, evPopOnBasis, expectedValueOnCurve, multilegPopOnCurve, RISK_FREE_R } from '$lib/data/riskMath.js';
import { legDecisionMetrics, legLiveSpot } from '$lib/data/legsDecisionColumns.js';

// Same curve as the Python run below; figures are the backend's own output
// (derivatives.expected_value / derivatives_payoff.multileg_pop).
const CURVE = Array.from({ length: 21 }, (_, i) => {
  const s = 18000 + 200 * i;
  return { spot: s, expiry_value: 50 * (300 - Math.max(0, s - 20500) - Math.max(0, 19500 - s)) };
});

describe('EV / POP match the backend at the same spot and DTE', () => {
  it.each([
    [20000, 10 / 365, RISK_FREE_R, 8250.06, 0.8195514381865034],
    [20100, 2.4 / 365, RISK_FREE_R, 14204.58, 0.9890793469167012],
    [20100, 2.4 / 365, 0, 14240.17, 0.9898104996438338],
  ])('S=%f T=%f drift=%f', (S, T, drift, ev, pop) => {
    expect(expectedValueOnCurve(CURVE, S, T, 0.18, drift)).toBeCloseTo(ev, 1);
    // normCdf is the Abramowitz-Stegun approximation (error < 1e-7).
    expect(multilegPopOnCurve(CURVE, S, T, 0.18, drift)).toBeCloseTo(pop, 5);
  });
});

describe('riskBasis: one spot, fractional days', () => {
  const strategy = { underlying: 'NIFTY', expiry: '2026-12-31', days_to_expiry: 2, spot: 20000, iv_proxy: 0.18 };
  const now = new Date('2026-12-30T15:30:00+05:30').getTime();

  it('takes the live spot and the clock while the strategy is current', () => {
    const b = riskBasis({ strategy, current: true, spot: 20100, nowMs: now });
    expect(b.S).toBe(20100);
    expect(b.dte).toBeCloseTo(1, 6);
    expect(b.drift).toBe(RISK_FREE_R);
  });
  it('keeps the strategy spot when it is stale for the selection', () =>
    expect(riskBasis({ strategy, current: false, spot: 90000, nowMs: now }).S).toBe(20000));
  it('MCX carries no drift', () => expect(riskDrift('CRUDEOIL')).toBe(0));

  it('past expiry is unknown, not zero', () => {
    const b = riskBasis({ strategy, current: true, spot: 20100, nowMs: now + 3 * 86_400_000 });
    expect(evPopOnBasis(CURVE, b, { ev: 5, pop: 0 })).toEqual({ ev: null, pop: null });
  });
  it('falls back to the server figures only when an input is missing', () => {
    const b = riskBasis({ strategy: { ...strategy, iv_proxy: 0 }, current: true, spot: 20100, nowMs: now });
    expect(evPopOnBasis(CURVE, b, { ev: 5, pop: 0.4 })).toEqual({ ev: 5, pop: 0.4 });
    const live = riskBasis({ strategy, current: true, spot: 20100, nowMs: now });
    expect(evPopOnBasis(CURVE, live, { ev: 5, pop: 0.4 }).ev).toBeCloseTo(expectedValueOnCurve(CURVE, 20100, 1 / 365, 0.18), 6);
  });
});

describe('Legs Dist σ uses the live spot', () => {
  const c = { symbol: 'NIFTY26DEC21000CE', qty: -50, underlying_ltp: 20000, exchange: 'NFO' };
  const lg = { opt_type: 'CE', strike: 21000, iv: 0.18 };
  const nowMs = new Date('2026-12-21T15:30:00+05:30').getTime();

  it('prefers the live spot of the same root', () => {
    const live = { root: 'NIFTY', expiry: '2026-12-31', spot: 20500, nowMs };
    const a = legDecisionMetrics({ c, lg, ltp: 10, live });
    const b = legDecisionMetrics({ c, lg, ltp: 10, nowMs });
    expect(a.distPct).toBeCloseTo((500 / 20500) * 100, 6);
    expect(b.distPct).toBeCloseTo(5, 6);
  });
  it('keeps the row price for another root, and for another MCX month', () => {
    expect(legLiveSpot(c, { root: 'BANKNIFTY', spot: 50000 })).toBeNull();
    expect(legLiveSpot({ symbol: 'CRUDEOIL26DEC6000CE' }, { root: 'CRUDEOIL', expiry: '2099-01-01', spot: 6000 })).toBeNull();
  });
});

// @ts-ignore - Vite raw-import suffix.
import page from '../../../routes/(algo)/admin/derivatives/+page.svelte?raw';
describe('payoff snapshot is independent of the tick', () => {
  it('the snapshot block and the merged risk read no live-spot figure', () => {
    const snap = page.slice(page.indexOf('const _payoffSnapshot = $derived'), page.indexOf('let _payoffSnapshotByRoot'));
    const risk = page.slice(page.indexOf('const _offsetCurve'), page.indexOf('const _mergedEv ='));
    for (const block of [snap, risk]) {
      expect(block.length).toBeGreaterThan(50);
      expect(block).not.toMatch(/_offsetDecision|_evPop|_risk\b|payoffSpot/);
    }
  });
});

// Two-expiry book. Figures from the backend's multileg_pop / expected_value with
// T = T_yrs_shared (the farthest option expiry, 30 days), sigma 0.2, r 0.07.
describe('two-expiry book: EV and POP use the farthest expiry, as the backend does', () => {
  const nowMs = Date.parse('2026-12-01T15:30:00+05:30');
  const curve = [];
  for (let s = 20000; s <= 30000; s += 25) curve.push({ spot: s, expiry_value: Math.abs(s - 25000) <= 500 ? 1000 : -1000 });
  const strategy = {
    underlying: 'NIFTY', expiry: '2026-12-02', days_to_expiry: 1, spot: 25000, iv_proxy: 0.2, multi_expiry: true,
    legs: [{ symbol: 'NEAR', opt_type: 'CE' }, { symbol: 'FAR', opt_type: 'PE' }, { symbol: 'HEDGE', opt_type: 'FUT' }],
  };
  const x = { NEAR: '2026-12-02', FAR: '2026-12-31', HEDGE: '2027-03-25' };
  const basisWith = (/** @type {any} */ expiryOf) => riskBasis({ strategy, current: true, spot: 25000, nowMs, expiryOf });

  it('matches the backend', () => {
    const basis = basisWith((/** @type {keyof typeof x} */ s) => x[s]);
    expect(basis.dte).toBeCloseTo(30, 6);
    const { ev, pop } = evPopOnBasis(curve, basis);
    expect(ev).toBeCloseTo(-441.85, 1);
    expect(pop).toBeCloseTo(0.2785822, 5);
  });

  it('keeps the server figures, not the near expiry, when the far expiry is unknown', () => {
    const basis = basisWith(() => undefined);
    expect(basis.dte).toBeNull();
    expect(evPopOnBasis(curve, basis, { ev: 1, pop: 0.5 })).toEqual({ ev: 1, pop: 0.5 });
  });
});
