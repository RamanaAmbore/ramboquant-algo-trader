/** Covered / to-close lots and pair grouping of the Paired and Exp Close grids (#179). */
import { describe, it, expect } from 'vitest';
import { planToBandRows, planToPairedRows, planCloseCount, planToCloseTotal } from '$lib/data/expiryClosePlan.js';
import {
  PAIR_LEGS, pairPlan, pairBook, pairKey, DEEP_PUT, FURTHER_PUT, NEAR_CALL, FUTURE, PAIR_ACCOUNT,
} from '../../../../e2e/fixtures/expiryPairBook.js';

const by = (rows, sym) => rows.filter((r) => r.symbol === sym);
const nums = (rows) => rows.map((r) => [r.symbol, r._covered, r._toClose]);
const EXPECTED = [
  [DEEP_PUT, 6, 14], [FURTHER_PUT, 3, 0], [FUTURE, 9, 0], [NEAR_CALL, 0, 12],
];
const sorted = (rows) => nums(rows).sort((a, b) => String(a[0]).localeCompare(String(b[0])));
const expectedSorted = [...EXPECTED].sort((a, b) => String(a[0]).localeCompare(String(b[0])));
const rows = (plan = pairPlan(), book = pairBook()) => planToBandRows(plan, book, book).commodity;
const paired = (plan = pairPlan(), book = pairBook()) => planToPairedRows(planToBandRows(plan, book, book), book);

describe('covered / to close', () => {
  it('both views: one row per position with the plan lots', () => {
    for (const out of [rows(), paired()]) {
      expect(out).toHaveLength(4);
      expect(sorted(out)).toEqual(expectedSorted);
    }
  });
  it('quantities stay the whole position; both views seed the same to-close quantity', () => {
    const [put] = by(rows(), DEEP_PUT);
    expect(put.qty).toBe(-2000);
    expect(put._toCloseQty).toBe(-1400);
    expect(by(rows(), FURTHER_PUT)[0]._toCloseQty).toBeNull();
    expect(by(paired(), DEEP_PUT)[0]._toCloseQty).toBe(-1400);
    expect(by(paired(), FURTHER_PUT)[0]._toCloseQty).toBeNull();
    expect(paired().every((r) => !r._replanning)).toBe(true);
  });
  it('a pair stays together, future last, and shares one tint; the call is apart', () => {
    for (const out of [rows(), paired()]) {
      const pair = out.filter((r) => r._pairKey);
      expect(pair.map((r) => r.symbol)).toEqual([DEEP_PUT, FURTHER_PUT, FUTURE]);
      const first = out.indexOf(pair[0]);
      expect(out.slice(first, first + 3)).toEqual(pair);
      expect(new Set(pair.map((r) => r._pairTint))).toEqual(new Set([0]));
      expect(by(out, NEAR_CALL)[0]._pairTint).toBeUndefined();
    }
  });
  it('counts and totals', () => {
    const bands = planToBandRows(pairPlan(), pairBook(), pairBook());
    expect(planCloseCount(bands)).toBe(2);
    expect(planToCloseTotal(bands.commodity)).toBe(26);
  });
  it('two accounts holding the same symbols are netted apart', () => {
    const other = PAIR_LEGS.filter((l) => l.symbol === DEEP_PUT).map((l) => ({
      ...l, id: pairKey(DEEP_PUT, 'ZH####'), leg_key: pairKey(DEEP_PUT, 'ZH####'), account: 'ZH####',
      pair_id: null, residual_qty: -2000 }));
    const book = [...pairBook(), { symbol: DEEP_PUT, account: 'ZH0000', leg_key: other[0].leg_key, qty: -2000, source: 'live', kind: 'opt' }];
    const out = paired(pairPlan([...PAIR_LEGS, ...other]), book);
    const mine = out.filter((r) => r.account === 'ZH0000');
    expect(nums(mine)).toEqual([[DEEP_PUT, 0, 20]]);
    expect(mine[0]._pairKey).toBeNull();
    expect(out.filter((r) => r._pairKey).every((r) => r.account === PAIR_ACCOUNT)).toBe(true);
  });
});

describe('not known is a dash, never 0', () => {
  it('no plan yet: Paired lists every open position without numbers', () => {
    const out = paired(null);
    expect(out).toHaveLength(4);
    expect(out.every((r) => r._covered === null && r._toClose === null)).toBe(true);
    expect(planToCloseTotal(out)).toBeNull();
  });
  it('unknown moneyness', () => {
    const legs = PAIR_LEGS.map((l) => (l.symbol === NEAR_CALL
      ? { ...l, moneyness: 'UNKNOWN', reason_code: 'UNKNOWN', needs_close: false, residual_qty: 0 } : l));
    const [call] = by(rows(pairPlan(legs)), NEAR_CALL);
    expect([call._covered, call._toClose]).toEqual([null, null]);
  });
  it('a partner that changed or left the book makes its whole pair unknown', () => {
    const changed = pairBook().map((r) => (r.symbol === FUTURE ? { ...r, qty: -500 } : r));
    const gone = pairBook().filter((r) => r.symbol !== FUTURE);
    for (const book of [changed, gone]) {
      const out = rows(pairPlan(), book);
      for (const sym of [DEEP_PUT, FURTHER_PUT]) {
        const [r] = by(out, sym);
        expect([r._covered, r._toClose, r._replanning]).toEqual([null, null, true]);
      }
      expect(by(out, NEAR_CALL)[0]._toClose).toBe(12);
    }
  });
});

describe('futures', () => {
  it('a partly used future shows its whole quantity and the lots it covers', () => {
    const legs = PAIR_LEGS.map((l) => (l.symbol === FUTURE
      ? { ...l, qty: -900, lots: -9, position_qty: -1200 } : l));
    const book = pairBook().map((r) => (r.symbol === FUTURE ? { ...r, qty: -1200 } : r));
    const [f] = by(rows(pairPlan(legs), book), FUTURE);
    expect([f.qty, f._covered, f._toClose]).toEqual([-1200, 9, 0]);
  });
  it('a future used by two expiries is one row, and joins their pairs', () => {
    const fut = PAIR_LEGS.find((l) => l.symbol === FUTURE);
    const legs = [
      ...PAIR_LEGS.filter((l) => l.symbol !== FUTURE && l.symbol !== FURTHER_PUT),
      { ...fut, qty: -600, lots: -6 },
      { ...fut, id: `${fut.id}#1`, qty: -300, lots: -3, pair_id: 'MCX-N2' },
      { ...PAIR_LEGS.find((l) => l.symbol === FURTHER_PUT), pair_id: 'MCX-N2' },
    ];
    const out = rows(pairPlan(legs));
    expect(by(out, FUTURE)).toHaveLength(1);
    expect(by(out, FUTURE)[0]._covered).toBe(9);
    expect(new Set(out.filter((r) => r._pairKey).map((r) => r._pairKey)).size).toBe(1);
  });
});

describe('Paired lists open positions only', () => {
  it('keeps a same-symbol row of another account that has no leg_key', () => {
    const other = { symbol: DEEP_PUT, account: 'ZG0001', qty: -100, source: 'live', kind: 'opt' };
    const out = paired(pairPlan(), /** @type {any[]} */ ([...pairBook(), other]));
    expect(by(out, DEEP_PUT).map((r) => r.account).sort()).toEqual([PAIR_ACCOUNT, 'ZG0001']);
  });

  it('drops drafts, closed rows and holdings; keeps a position the plan does not know', () => {
    const extra = [
      { symbol: 'CRUDEOIL27JAN6000PE', account: PAIR_ACCOUNT, qty: -100, source: 'live', kind: 'opt' },
      { symbol: 'CRUDEOIL27JAN6100PE', account: PAIR_ACCOUNT, qty: 0, source: 'live', kind: 'opt' },
      { symbol: 'CRUDEOIL27JAN6200PE', account: PAIR_ACCOUNT, qty: -100, source: 'draft', kind: 'opt' },
      { symbol: 'SILVERBEES', account: PAIR_ACCOUNT, qty: 10, source: 'live', kind: 'eq' },
    ];
    const out = paired(pairPlan(), /** @type {any[]} */ ([...pairBook(), ...extra]));
    expect(out.map((r) => r.symbol)).toContain('CRUDEOIL27JAN6000PE');
    expect(out).toHaveLength(5);
  });
});

describe('#177: Paired drops a closed contract the book still holds', () => {
  // 26 Dec (winter): MCX closes 23:55 IST. NFO closes 15:30 IST.
  const at = (hhmm, day = '2026-12-29') => Date.parse(`${day}T${hhmm}:00+05:30`);
  const insts = (x, e = 'MCX') => () => ({ x, e });
  const held = (o = {}) => ({ symbol: 'CRUDEOIL26DECFUT', account: PAIR_ACCOUNT, qty: -100, source: 'live', kind: 'fut', ...o });
  const listed = (row, getInstrument, nowMs) => planToPairedRows(
    { equity: [], commodity: [] }, [row], {}, { getInstrument, nowMs }).length === 1;

  it.each(['fut', 'opt'])('%s: listed before the close, gone from it', (kind) => {
    const g = insts('2026-12-29');
    expect(listed(held({ kind }), g, at('23:54'))).toBe(true);
    expect(listed(held({ kind }), g, at('23:55'))).toBe(false);
  });
  it('uses the exchange close', () => {
    const g = insts('2026-12-29', 'NFO');
    expect(listed(held(), g, at('15:29'))).toBe(true);
    expect(listed(held(), g, at('15:30'))).toBe(false);
  });
  it('past expiry is gone, a later month stays', () => {
    expect(listed(held(), insts('2026-12-28'), at('09:00'))).toBe(false);
    expect(listed(held(), insts('2027-01-19'), at('09:00'))).toBe(true);
  });
  it('unknown expiry is kept unless the freeze flag says expired', () => {
    expect(listed(held(), () => null, at('23:59'))).toBe(true);
    expect(listed(held({ _expired: true }), () => null, at('23:59'))).toBe(true);
    expect(listed(held({ _expiredFrozen: true }), () => null, at('23:59'))).toBe(false);
  });
  it('a sim row is not judged by the real clock', () => {
    expect(listed(held({ source: 'sim' }), insts('2026-12-28'), at('09:00'))).toBe(true);
  });
});
