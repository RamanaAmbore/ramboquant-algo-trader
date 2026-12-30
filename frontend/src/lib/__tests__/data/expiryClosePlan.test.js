/**
 * expiryClosePlan.test.js — the backend close plan renders the SAME grid rows
 * the browser netting used to produce (issue 126). The EXPECTED rows below are
 * literal captures of the legacy computeExpiryBands output on the same book
 * (CRUDEOIL CE-300 / CE+200 / PE-100 spot 6100; NIFTY PE-50 x2 spot 24500).
 */
import { describe, it, expect } from 'vitest';
import {
  planToBandRows, planNotices, maskAcct, planCloseCount, planEmptyText, planBookSignature,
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
          needs_close: true, reason: 'ITM equity — physical settlement risk', order_status: 'OPEN',
          leg_key: 'Z1####|NFO|NIFTY26DEC25000PE|NRML' }),
        leg({ id: 'e', symbol: 'NIFTY26DEC24000PE', underlying: 'NIFTY', option_type: 'PE', qty: -50, lots: -1,
          moneyness: 'OTM', reason: 'OTM by ₹500' }),
      ], pairs: [] },
  ],
};

/** The broker book holding every leg of a plan as it stands. */
const bookOf = (/** @type {any} */ plan) => (plan?.exchanges || []).flatMap((/** @type {any} */ e) => e.legs.map((/** @type {any} */ l) =>
  ({ symbol: l.symbol, account: l.account, leg_key: l.leg_key, qty: l.position_qty ?? l.qty, source: 'live' })));
const rowsOf = (/** @type {any} */ plan) => planToBandRows(plan, [], bookOf(plan));

const slim = (r) => ({ symbol: r.symbol, qty: r.qty, band: r._band, pair: r._pairKey,
  covered: r._covered, toClose: r._toClose, tint: r._pairTint });

describe('planToBandRows — one row per position', () => {
  const out = rowsOf(PLAN);
  it('equity rows: ITM to close, OTM has nothing to close', () => {
    expect(out.equity.map(slim)).toEqual([
      { symbol: 'NIFTY26DEC25000PE', qty: -50, band: 'close', pair: null, covered: 0, toClose: 1, tint: undefined },
      { symbol: 'NIFTY26DEC24000PE', qty: -50, band: 'otm', pair: null, covered: 0, toClose: 0, tint: undefined },
    ]);
  });
  it('commodity rows: a partly netted leg is one row with both numbers; pair first', () => {
    expect(out.commodity.map(slim)).toEqual([
      { symbol: 'CRUDEOIL26DEC5800CE', qty: -300, band: 'close', pair: 'commodity:P-aaa', covered: 2, toClose: 1, tint: 0 },
      { symbol: 'CRUDEOIL26DEC5900CE', qty: 200, band: 'netted', pair: 'commodity:P-aaa', covered: 2, toClose: 0, tint: 0 },
      { symbol: 'CRUDEOIL26DEC6000PE', qty: -100, band: 'otm', pair: null, covered: 0, toClose: 0, tint: undefined },
    ]);
    expect(out.commodity[0]._toCloseQty).toBe(-100);
    expect(out.commodity[0].lots).toBeUndefined();
  });
});

describe('planToBandRows — join and tints', () => {
  const KEY1 = 'Z1####|NFO|NIFTY26DEC25000PE|NRML';
  const KEY2 = 'Z2####|NFO|NIFTY26DEC25000PE|NRML';
  it('joins a candidate by leg_key equality, keeps its live fields and REAL account', () => {
    const cand = { symbol: 'NIFTY26DEC25000PE', account: 'ZG0790', leg_key: KEY1, qty: -50, ltp: 12.5, avg_cost: 80, source: 'live', kind: 'opt' };
    const out = planToBandRows(PLAN, [cand]);
    const r = out.equity.find(x => x.symbol === 'NIFTY26DEC25000PE');
    expect(r.ltp).toBe(12.5);
    expect(r.account).toBe('ZG0790');
    expect(out.equity).toHaveLength(1);       // the other plan leg is not in the book
  });
  it('two accounts holding the same symbol each join their own row (no masked-account guess)', () => {
    const plan = { exchanges: [{ exchange: 'NFO', legs: [
      leg({ id: KEY1, leg_key: KEY1, account: 'Z1####', symbol: 'NIFTY26DEC25000PE', option_type: 'PE', qty: -50, lots: -1, needs_close: true }),
      leg({ id: KEY2, leg_key: KEY2, account: 'Z2####', symbol: 'NIFTY26DEC25000PE', option_type: 'PE', qty: -100, lots: -2, needs_close: true }),
    ] }] };
    const c1 = { symbol: 'NIFTY26DEC25000PE', account: 'ZG0790', leg_key: KEY1, qty: -50, ltp: 1, source: 'live' };
    const c2 = { symbol: 'NIFTY26DEC25000PE', account: 'ZG1234', leg_key: KEY2, qty: -100, ltp: 2, source: 'live' };
    const rows = planToBandRows(plan, [c2, c1]).equity;
    expect(rows.map(r => [r.account, r.ltp])).toEqual([['ZG0790', 1], ['ZG1234', 2]]);
  });
  it('a leg whose leg_key matches nothing is not listed, even if the masked symbol matches', () => {
    const c = { symbol: 'NIFTY26DEC25000PE', account: 'ZG0790', leg_key: 'Z9####|NFO|NIFTY26DEC25000PE|NRML', qty: -50, ltp: 9, source: 'live' };
    expect(planToBandRows(PLAN, [c]).equity).toEqual([]);
  });
  it('legacy fallback (masked account + symbol, unique) applies only to a leg with no leg_key', () => {
    const noKey = { exchanges: [{ exchange: 'NFO', legs: [
      leg({ id: 'q', account: 'ZG####', symbol: 'NIFTY26DEC25000PE', qty: -50, needs_close: true })] }] };
    const c1 = { symbol: 'NIFTY26DEC25000PE', account: 'ZG0790', qty: -50, ltp: 1, source: 'live' };
    expect(planToBandRows(noKey, [c1]).equity).toHaveLength(1);
    expect(planToBandRows(noKey, [c1, { ...c1, account: 'ZG1234' }]).equity).toEqual([]);
  });
  it('lists no leg the book does not hold', () => {
    expect(planToBandRows(PLAN, [])).toEqual({ equity: [], commodity: [] });
    expect(rowsOf(PLAN).commodity).toHaveLength(3);
  });
  it('pair tints cycle 0..4 per pair and are distinct for adjacent pairs', () => {
    const legs = [];
    const pairs = [];
    for (let i = 0; i < 6; i++) {
      legs.push(leg({ id: `x${i}`, symbol: `S${i}A`, qty: 100, pair_id: `p${i}` }));
      legs.push(leg({ id: `y${i}`, symbol: `S${i}B`, qty: -100, pair_id: `p${i}` }));
    }
    const out = rowsOf({ exchanges: [{ exchange: 'MCX', netting: true, legs, pairs }] });
    const byPair = {};
    for (const r of out.commodity) byPair[r._pairKey] = r._pairTint;
    expect(Object.values(byPair)).toEqual([0, 1, 2, 3, 4, 0]);
  });
  it('an empty or missing plan yields empty rows', () => {
    expect(planToBandRows(null, [])).toEqual({ equity: [], commodity: [] });
    expect(planToBandRows({ exchanges: [] }, [])).toEqual({ equity: [], commodity: [] });
  });
});

describe('helpers', () => {
  it('maskAcct masks raw ids and leaves masked ones', () => {
    expect(maskAcct('ZG0000')).toBe('ZG####');
    expect(maskAcct('ZG####')).toBe('ZG####');
  });
  it('planCloseCount counts close rows in both segments', () => {
    expect(planCloseCount(rowsOf(PLAN))).toBe(2);
  });
  it('NFO (netting=false) never produces netted rows; MCX does', () => {
    const o = rowsOf(PLAN);
    expect(o.equity.some(r => r._band === 'netted')).toBe(false);
    expect(o.commodity.some(r => r._band === 'netted')).toBe(true);
  });
});

describe('as-built plan fields', () => {
  it('planNotices: degraded / unavailable per exchange, ok is silent, account ids masked', () => {
    const plan = { exchanges: [
      { exchange: 'MCX', status: 'ok', note: '', legs: [] },
      { exchange: 'NFO', status: 'degraded', note: 'frame from ZG0790 substituted', legs: [] },
      { exchange: 'BFO', status: 'unavailable', note: '', legs: [] },
    ] };
    const n = planNotices(plan);
    expect(n.map(x => [x.exchange, x.status])).toEqual([['NFO', 'degraded'], ['BFO', 'unavailable']]);
    expect(n[0].text).toContain('ZG####');
    expect(n[0].text).not.toContain('ZG0790');
    expect(planNotices(null)).toEqual([]);
  });
  it('FUT offsetting leg: whole position, covers the used quantity, nothing to close', () => {
    const plan = { exchanges: [{ exchange: 'MCX', status: 'ok', legs: [
      leg({ id: 'f', leg_key: 'Z1####|MCX|CRUDEOIL26DECFUT|NRML', symbol: 'CRUDEOIL26DECFUT', option_type: 'FUT',
        qty: 100, position_qty: 300, lots: null, moneyness: '', pair_id: 'p', residual_qty: 0 }),
    ] }] };
    const r = rowsOf(plan).commodity[0];
    expect([r._band, r.kind, r.qty]).toEqual(['netted', 'fut', 300]);
    expect([r._covered, r._toClose]).toEqual([null, 0]);   // contract size unknown: a dash
    expect(r.lots).toBeUndefined();
  });
  it('a joined row with unknown plan lots keeps the candidate lots', () => {
    const plan = { exchanges: [{ exchange: 'NFO', legs: [
      leg({ id: 'k', leg_key: 'K', symbol: 'S', qty: -50, lots: null, needs_close: true })] }] };
    const c = { symbol: 'S', account: 'ZG0790', leg_key: 'K', qty: -50, lots: -1, source: 'live' };
    expect(planToBandRows(plan, [c]).equity[0].lots).toBe(-1);
  });
});

describe('preview of the selected expiry (#146)', () => {
  const sel = { plan: { exchanges: [] }, error: '', underlying: 'NIFTY', expiries: ['2027-03-30'] };

  it('says why the grid is empty', () => {
    expect(planEmptyText(sel)).toBe(
      'No open option or future positions in NIFTY for expiry 2027-03-30 for the selected accounts.');
    expect(planEmptyText({ ...sel, plan: null })).toContain('Loading');
    expect(planEmptyText({ ...sel, error: 'HTTP 500' })).toContain('did not load');
    expect(planEmptyText({ ...sel, plan: { exchanges: [{ status: 'unavailable' }] } })).toContain('not known');
  });

  it('turns a load error into a notice with account ids masked', () => {
    const [n] = planNotices(null, 'HTTP 500 for ZG0790');
    expect(n.status).toBe('unavailable');
    expect(n.text).toContain('failed to load - HTTP 500');
    expect(n.text).not.toContain('ZG0790');
  });

  it('keeps a future with no option as a no-close row with its full quantity', () => {
    const rows = planToBandRows({ exchanges: [{ exchange: 'NFO', legs: [
      leg({ id: 'f', symbol: 'NIFTY27MARFUT', option_type: 'FUT', qty: -75, position_qty: -75, moneyness: '' }),
    ] }] }, [], [{ symbol: 'NIFTY27MARFUT', account: 'ZG####', qty: -75, source: 'live' }]).equity;
    expect(rows.map(r => [r._band, r.kind, r.qty, r._covered, r._toClose])).toEqual([['otm', 'fut', -75, 0, 0]]);
  });
});

describe('closed positions (#171)', () => {
  const plan = { exchanges: [{ exchange: 'NFO', legs: [leg({ id: 'k', leg_key: 'k', symbol: 'S', qty: -50, needs_close: true })] }] };
  const row = (o) => ({ symbol: 'S', account: 'ZG0001', leg_key: 'k', source: 'live', qty: -50, ...o });
  const count = (cands) => planToBandRows(plan, cands).equity.length;

  it('drops a leg whose live rows are all at zero quantity', () => {
    expect(count([row({ qty: 0 })])).toBe(0);
    expect(count([row({ qty: 0 }), row({ qty: 0 })])).toBe(0);
  });
  it('lists only what the book holds: not drafts, unknown quantities or provisional rows', () => {
    expect(count([row()])).toBe(1);
    expect(count([row({ qty: 0 }), row()])).toBe(1);
    expect(count([])).toBe(0);
    expect(count([row({ qty: null })])).toBe(0);
    expect(count([row({ source: 'draft' })])).toBe(0);
    expect(count([row({ source: 'provisional' })])).toBe(0);
  });
  it('a plan older than the book shows the book quantity and offers no close', () => {
    const out = planToBandRows(plan, [row({ qty: -25 })]);
    const [r] = out.equity;
    expect([r.qty, r._band, r._replanning, r._covered, r._toClose]).toEqual([-25, 'otm', true, null, null]);
    expect(planCloseCount(out)).toBe(0);
  });
  it('the page filters do not decide what is in the book', () => {
    expect(planToBandRows(plan, [], [row()]).equity).toHaveLength(1);
    expect(planToBandRows(plan, [row()], []).equity).toEqual([]);
  });
  it('says the book could not be read', () => {
    expect(planEmptyText({ plan, error: '', underlying: 'S', expiries: [], bookError: true })).toContain('could not be read');
  });
  it('signature follows live quantities only', () => {
    const a = planBookSignature([row(), row({ leg_key: 'j', qty: 5 })]);
    expect(planBookSignature([row({ leg_key: 'j', qty: 5, ltp: 9 }), row({ ltp: 1 }), row({ source: 'draft' })])).toBe(a);
    expect(planBookSignature([row({ qty: 0 }), row({ leg_key: 'j', qty: 5 })])).not.toBe(a);
  });
});

describe('a leg is one row, never split (#179)', () => {
  const leg = { id: 'k', leg_key: 'k', account: 'ZG####', symbol: 'GOLD27MAR60000CE', option_type: 'CE',
    qty: -600, lots: -6, pair_id: 'MCX-N1', residual_qty: -300, needs_close: true, moneyness: 'ITM' };
  const piece = (qty, pnl, extra = {}) => ({ leg_key: 'k', account: 'ZG0000', symbol: leg.symbol, source: 'live',
    qty, pnl, realised: 0, unrealised: pnl, lots: qty / 100, ...extra });
  const rowsFor = (candidates) =>
    planToBandRows({ exchanges: [{ exchange: 'MCX', legs: [leg] }] }, candidates).commodity;

  it('keeps the whole P&L and lots on the row', () => {
    const [r, ...more] = rowsFor([piece(-600, 900)]);
    expect(more).toEqual([]);
    expect([r.qty, r.lots, r.pnl, r._covered, r._toClose]).toEqual([-600, -6, 900, 3, 3]);
  });

  it('joins the whole leg when the Legs grid holds it as lot pieces', () => {
    const lot = { _isLotSplit: true, _storeKey: 'sk' };
    const [r, ...more] = rowsFor([piece(-450, 600, { ...lot, _lotFraction: 0.75 }),
      piece(-150, 300, { ...lot, _lotFraction: 0.25 })]);
    expect(more).toEqual([]);
    expect(r.pnl).toBe(900);
  });
});
