/**
 * expiryClosePlan.test.js — the backend close plan renders the SAME grid rows
 * the browser netting used to produce (issue 126). The EXPECTED rows below are
 * literal captures of the legacy computeExpiryBands output on the same book
 * (CRUDEOIL CE-300 / CE+200 / PE-100 spot 6100; NIFTY PE-50 x2 spot 24500).
 */
import { describe, it, expect } from 'vitest';
import {
  planToBandRows, planNotices, planBand, ORDER_STATUS_LABEL, planReason, maskAcct, planCloseCount, REPLANNING_REASON, PLAN_BAND_LABEL, planEmptyText, planBookSignature,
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

const slim = (r) => ({ symbol: r.symbol, qty: r.qty, band: r._band, pairId: r._pairId, closeId: r._closeId,
  tint: r._pairTint, resid: r._residualQty, reason: r._reason });

describe('planToBandRows — characterises the legacy netting output', () => {
  const out = rowsOf(PLAN);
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
    expect(rowsOf(PLAN).commodity).toHaveLength(4);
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
  it('FUT offsetting leg: netted, residual 0, unjoined row shows the whole position qty and null lots', () => {
    const plan = { exchanges: [{ exchange: 'MCX', status: 'ok', legs: [
      leg({ id: 'f', leg_key: 'Z1####|MCX|CRUDEOIL26DECFUT|NRML', symbol: 'CRUDEOIL26DECFUT', option_type: 'FUT',
        qty: 100, position_qty: 300, lots: null, moneyness: 'UNKNOWN', pair_id: 'p', residual_qty: 0 }),
    ] }] };
    const r = rowsOf(plan).commodity[0];
    expect(r._band).toBe('netted');
    expect(r._optType).toBe('FUT');
    expect(r.kind).toBe('fut');
    expect(r.qty).toBe(300);
    expect(r.lots).toBeNull();
    expect(r._positionQty).toBe(300);
    expect(r._moneyness).toBe('UNKNOWN');
  });
  it('UNKNOWN moneyness without reason falls back to the moneyness text; chip labels incl. OPERATOR_CANCELLED', () => {
    expect(planReason({ moneyness: 'UNKNOWN' }, 'otm', 1)).toBe('UNKNOWN');
    expect(ORDER_STATUS_LABEL.OPERATOR_CANCELLED).toBe('op-cancelled');
    expect(ORDER_STATUS_LABEL.UNFILLED).toBe('unfilled');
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
    expect(rows.map(r => [r._band, r.kind, r.qty])).toEqual([['otm', 'fut', -75]]);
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
    expect([r.qty, r._band, r._replanning, r._reason]).toEqual([-25, 'otm', true, REPLANNING_REASON]);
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

describe('split rows carry their share of the leg (audit 2026-12-30)', () => {
  const leg = { id: 'k', leg_key: 'k', account: 'ZG####', symbol: 'GOLD27MAR60000CE', option_type: 'CE',
    qty: -600, lots: -6, pair_id: 'MCX-N1', residual_qty: -300, needs_close: true, moneyness: 'ITM' };
  const piece = (qty, pnl, extra = {}) => ({ leg_key: 'k', account: 'ZG0000', symbol: leg.symbol, source: 'live',
    qty, pnl, realised: 0, unrealised: pnl, prev_settlement_pnl: pnl / 2, lots: qty / 100, ...extra });
  const rowsFor = (candidates, /** @type {any} */ planLeg = leg) =>
    planToBandRows({ exchanges: [{ exchange: 'MCX', legs: [planLeg] }] }, candidates).commodity;
  const sum = (rows, f) => rows.reduce((s, r) => s + r[f], 0);

  it('splits lots, P&L and the day baseline between the netted and close rows', () => {
    const rows = rowsFor([piece(-600, 900)]);
    expect(rows.map(r => [r._band, r._residualQty, r.lots])).toEqual([['close', -300, -3], ['netted', -300, -3]]);
    for (const f of ['pnl', 'unrealised']) expect(sum(rows, f)).toBe(900);
    expect(sum(rows, 'prev_settlement_pnl')).toBe(450);
    expect(rows.map(r => r._lotFraction)).toEqual([0.5, 0.5]);
  });

  it('joins the whole leg when the Legs grid holds it as lot pieces', () => {
    const lot = { _isLotSplit: true, _storeKey: 'sk' };
    const rows = rowsFor([piece(-450, 600, { ...lot, _lotFraction: 0.75 }),
      piece(-150, 300, { ...lot, _lotFraction: 0.25 })]);
    expect(sum(rows, 'pnl')).toBe(900);
    expect(rows.map(r => r.lots)).toEqual([-3, -3]);
  });

  it('a future used only in part shows the used lots and the used share', () => {
    const fut = { id: 'k', leg_key: 'k', account: 'ZG####', symbol: 'GOLDM27MARFUT', option_type: 'FUT',
      qty: -20, lots: -2, position_qty: -60, pair_id: 'MCX-N1', residual_qty: 0, needs_close: false };
    const [row] = rowsFor([piece(-60, 900, { symbol: fut.symbol, lots: -6 })], fut);
    expect([row._residualQty, row.lots, row.pnl]).toEqual([-20, -2, 300]);
  });
});
