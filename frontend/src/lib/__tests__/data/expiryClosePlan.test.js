/**
 * expiryClosePlan.test.js — the backend close plan renders the SAME grid rows
 * the browser netting used to produce (issue 126). The EXPECTED rows below are
 * literal captures of the legacy computeExpiryBands output on the same book
 * (CRUDEOIL CE-300 / CE+200 / PE-100 spot 6100; NIFTY PE-50 x2 spot 24500).
 */
import { describe, it, expect } from 'vitest';
import {
  planToBandRows, planBand, planReason, maskAcct, planCloseCount, PLAN_BAND_LABEL,
} from '$lib/data/expiryClosePlan.js';

const leg = (o) => ({
  id: 'L', account: 'ZG####', symbol: 'X', underlying: 'CRUDEOIL', option_type: 'CE', strike: 1,
  expiry: '2026-12-28', qty: 0, lots: 0, moneyness: 'ITM', depth_pct: 1, pair_id: null,
  residual_qty: 0, needs_close: false, reason: '', order_status: null, ...o,
});

const PLAN = {
  generated_at: '2026-12-26T10:00:00Z',
  exchanges: [
    { exchange: 'MCX', netting: true, close_utc: '2026-12-28T18:00:00Z', cycle: 1,
      legs: [
        leg({ id: 'a', symbol: 'CRUDEOIL26DEC5800CE', qty: -300, lots: -3, pair_id: 'P-aaa', residual_qty: -100,
          needs_close: true, reason: 'Unhedged ITM commodity (residual qty -100)' }),
        leg({ id: 'b', symbol: 'CRUDEOIL26DEC5900CE', qty: 200, lots: 2, pair_id: 'P-aaa', residual_qty: 0 }),
        leg({ id: 'c', symbol: 'CRUDEOIL26DEC6000PE', option_type: 'PE', qty: -100, lots: -1, moneyness: 'OTM',
          reason: 'OTM by ₹100' }),
      ],
      pairs: [{ pair_id: 'P-aaa', legs: ['a', 'b'], kind: 'opt_opt' }] },
    { exchange: 'NFO', netting: false, close_utc: '2026-12-29T10:00:00Z', cycle: null,
      legs: [
        leg({ id: 'd', symbol: 'NIFTY26DEC25000PE', underlying: 'NIFTY', option_type: 'PE', qty: -50, lots: -1,
          needs_close: true, reason: 'ITM equity — physical settlement risk', order_status: 'OPEN' }),
        leg({ id: 'e', symbol: 'NIFTY26DEC24000PE', underlying: 'NIFTY', option_type: 'PE', qty: -50, lots: -1,
          moneyness: 'OTM', reason: 'OTM by ₹500' }),
      ], pairs: [] },
  ],
};

const slim = (r) => ({ symbol: r.symbol, qty: r.qty, band: r._band, pairId: r._pairId, closeId: r._closeId,
  tint: r._pairTint, resid: r._residualQty, reason: r._reason });

describe('planToBandRows — characterises the legacy netting output', () => {
  const out = planToBandRows(PLAN, []);
  it('equity rows: ITM closes (C1), OTM is ok', () => {
    expect(out.equity.map(slim)).toEqual([
      { symbol: 'NIFTY26DEC25000PE', qty: -50, band: 'close', closeId: 'C1', resid: -50,
        reason: 'ITM equity — physical settlement risk', pairId: undefined, tint: undefined },
      { symbol: 'NIFTY26DEC24000PE', qty: -50, band: 'otm', resid: -50, reason: 'OTM by ₹500',
        pairId: undefined, closeId: undefined, tint: undefined },
    ]);
  });
  it('commodity rows: residual close piece, netted split pair N1 tint 0, OTM last', () => {
    expect(out.commodity.map(slim)).toEqual([
      { symbol: 'CRUDEOIL26DEC5800CE', qty: -300, band: 'close', closeId: 'C1', resid: -100,
        reason: 'Unhedged ITM commodity (residual qty -100)', pairId: undefined, tint: undefined },
      { symbol: 'CRUDEOIL26DEC5800CE', qty: -300, band: 'netted', pairId: 'N1', tint: 0, resid: -200,
        reason: 'Netted (split -300→-200)', closeId: undefined },
      { symbol: 'CRUDEOIL26DEC5900CE', qty: 200, band: 'netted', pairId: 'N1', tint: 0, resid: 200,
        reason: 'Netted — broker settles at expiry', closeId: undefined },
      { symbol: 'CRUDEOIL26DEC6000PE', qty: -100, band: 'otm', resid: -100, reason: 'OTM by ₹100',
        pairId: undefined, closeId: undefined, tint: undefined },
    ]);
  });
  it('split pieces carry lots derived from the contract size; plan fields ride along', () => {
    const [close, netted] = out.commodity;
    expect(close.lots).toBe(-1);
    expect(netted.lots).toBe(-2);
    expect(close._moneyness).toBe('ITM');
    expect(out.equity[0]._orderStatus).toBe('OPEN');
  });
});

describe('planToBandRows — join, tints, ids', () => {
  it('joins a candidate by masked account and keeps its live fields and real account', () => {
    const cand = { symbol: 'NIFTY26DEC25000PE', account: 'ZG0790', qty: -50, ltp: 12.5, avg_cost: 80, source: 'live', kind: 'opt' };
    const out = planToBandRows(PLAN, [cand]);
    const r = out.equity.find(x => x.symbol === 'NIFTY26DEC25000PE');
    expect(r.ltp).toBe(12.5);
    expect(r.account).toBe('ZG0790');
    expect(r._planUnjoined).toBe(false);
    expect(out.equity.find(x => x.symbol === 'NIFTY26DEC24000PE')._planUnjoined).toBe(true);
  });
  it('an ambiguous join (two accounts share the masked key) is left unjoined, never guessed', () => {
    const c1 = { symbol: 'NIFTY26DEC25000PE', account: 'ZG0790', qty: -50, ltp: 1, source: 'live' };
    const c2 = { symbol: 'NIFTY26DEC25000PE', account: 'ZG1234', qty: -50, ltp: 2, source: 'live' };
    const r = planToBandRows(PLAN, [c1, c2]).equity.find(x => x.symbol === 'NIFTY26DEC25000PE');
    expect(r._planUnjoined).toBe(true);
    expect(r.ltp).toBeNull();
  });
  it('never drops a plan leg that has no candidate row', () => {
    const out = planToBandRows(PLAN, []);
    expect(out.equity).toHaveLength(2);
    expect(out.commodity).toHaveLength(4);
  });
  it('pair tints cycle 0..4 per pair and are distinct for adjacent pairs', () => {
    const legs = [];
    const pairs = [];
    for (let i = 0; i < 6; i++) {
      legs.push(leg({ id: `x${i}`, symbol: `S${i}A`, qty: 100, pair_id: `p${i}` }));
      legs.push(leg({ id: `y${i}`, symbol: `S${i}B`, qty: -100, pair_id: `p${i}` }));
    }
    const out = planToBandRows({ exchanges: [{ exchange: 'MCX', netting: true, legs, pairs }] }, []);
    const byPair = {};
    for (const r of out.commodity) byPair[r._pairId] = r._pairTint;
    expect(Object.values(byPair)).toEqual([0, 1, 2, 3, 4, 0]);
  });
  it('an empty or missing plan yields empty rows', () => {
    expect(planToBandRows(null, [])).toEqual({ equity: [], commodity: [] });
    expect(planToBandRows({ exchanges: [] }, [])).toEqual({ equity: [], commodity: [] });
  });
});

describe('helpers', () => {
  it('planBand: pair -> netted, needs_close -> close, else ok(otm key)', () => {
    expect(planBand({ pair_id: 'p' })).toBe('netted');
    expect(planBand({ needs_close: true })).toBe('close');
    expect(planBand({})).toBe('otm');
    expect(PLAN_BAND_LABEL).toEqual({ close: 'to-close', netted: 'netted', otm: 'ok' });
  });
  it('reason: backend text wins; ITM+buffer fallback names the buffer', () => {
    expect(planReason({ reason: 'x' }, 'close', 1)).toBe('x');
    expect(planReason({ moneyness: 'ITM+buffer' }, 'close', -2)).toMatch(/^ITM\+buffer/);
    expect(planReason({ moneyness: 'NTM' }, 'otm', 1)).toBe('NTM');
  });
  it('maskAcct masks raw ids and leaves masked ones', () => {
    expect(maskAcct('ZG0790')).toBe('ZG####');
    expect(maskAcct('ZG####')).toBe('ZG####');
  });
  it('planCloseCount counts close rows in both segments', () => {
    expect(planCloseCount(planToBandRows(PLAN, []))).toBe(2);
  });
  it('NFO (netting=false) never produces netted rows; MCX does', () => {
    const o = planToBandRows(PLAN, []);
    expect(o.equity.some(r => r._band === 'netted')).toBe(false);
    expect(o.commodity.some(r => r._band === 'netted')).toBe(true);
  });
});
