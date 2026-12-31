/** Bucket headings and C/N pair labels of the Exp Close and Paired grids (#179). */
import { describe, it, expect } from 'vitest';
import {
  planToBandRows, planToPairedRows, planToExpiryRows, planCloseCount,
} from '$lib/data/expiryClosePlan.js';
import { bucketHeads, bucketHelp, labelHelp, BUCKET_LABEL, BUCKET_HINT } from '$lib/data/expiryBuckets.js';
import {
  PAIR_LEGS, pairPlan, pairBook, pairKey, DEEP_PUT, FURTHER_PUT, NEAR_CALL, FUTURE, PAIR_ACCOUNT,
} from '../../../../e2e/fixtures/expiryPairBook.js';

const legOf = (sym, o = {}) => ({
  ...PAIR_LEGS.find((l) => l.symbol === DEEP_PUT), id: pairKey(sym), leg_key: pairKey(sym), symbol: sym,
  pair_id: null, residual_qty: 0, needs_close: false, ...o,
});
const bookOf = (legs) => [...new Map(legs.map((l) => [l.leg_key, {
  symbol: l.symbol, account: PAIR_ACCOUNT, leg_key: l.leg_key, qty: l.position_qty ?? l.qty, source: 'live',
  kind: l.option_type === 'FUT' ? 'fut' : 'opt',
}])).values()];
const expiry = (legs = PAIR_LEGS, book = bookOf(legs)) =>
  planToExpiryRows(planToBandRows(pairPlan(legs), book, book));
const paired = (legs = PAIR_LEGS, book = bookOf(legs)) =>
  planToPairedRows(planToBandRows(pairPlan(legs), book, book), book);
const at = (rows, sym) => rows.find((r) => r.symbol === sym);
const tag = (r) => [r._bucket, r._closeId, r._netId];

const OTM = legOf('CRUDEOIL26DEC5000PE', { option_type: 'PE', qty: -100, moneyness: 'OTM' });
const LONE_FUT = legOf('CRUDEOIL27JANFUT', {
  option_type: 'FUT', qty: 100, position_qty: 100, moneyness: '', reason_code: 'future', expiry: null,
});
const UNKNOWN = legOf('CRUDEOIL26DEC7000CE', { option_type: 'CE', qty: -100, moneyness: 'UNKNOWN', reason_code: 'UNKNOWN' });

describe('buckets and pair labels', () => {
  it('partly netted leg has both labels, its partners only N, pair kept under To close', () => {
    for (const rows of [expiry(), paired()]) {
      const put = at(rows, DEEP_PUT);
      expect(put._bucket).toBe('close');
      expect(put._closeId).toMatch(/^C\d$/);
      expect(put._netId).toBe('N1');
      expect(tag(at(rows, FURTHER_PUT))).toEqual(['close', null, 'N1']);
      expect(tag(at(rows, FUTURE))).toEqual(['close', null, 'N1']);
      expect(at(rows, NEAR_CALL)._netId).toBeNull();
      expect(rows.map((r) => r._closeId).filter(Boolean).sort()).toEqual(['C1', 'C2']);
    }
  });

  it('fully netted option and future go under Netted, both labelled', () => {
    const legs = [
      legOf(FURTHER_PUT, { qty: -300, pair_id: 'p', moneyness: 'ITM' }),
      { ...PAIR_LEGS[3], qty: -300, position_qty: -300, pair_id: 'p' },
    ];
    expect(expiry(legs).map(tag)).toEqual([['netted', null, 'N1'], ['netted', null, 'N1']]);
  });

  it('a future covering two expiries is one row in one pair', () => {
    const fut = PAIR_LEGS[3];
    const legs = [
      legOf(DEEP_PUT, { qty: -300, pair_id: 'a' }),
      legOf(FURTHER_PUT, { qty: -300, pair_id: 'b', expiry: '2027-01-15' }),
      { ...fut, qty: -300, position_qty: -600, pair_id: 'a' },
      { ...fut, qty: -300, position_qty: -600, pair_id: 'b' },
    ];
    const rows = expiry(legs);
    expect(rows).toHaveLength(3);
    expect(rows.map(tag)).toEqual(Array(3).fill(['netted', null, 'N1']));
  });

  it('unpaired future under Futures, OTM option under OTM, unknown under Not known', () => {
    const rows = expiry([...PAIR_LEGS, OTM, LONE_FUT, UNKNOWN]);
    expect(tag(at(rows, OTM.symbol))).toEqual(['otm', null, null]);
    expect(tag(at(rows, LONE_FUT.symbol))).toEqual(['fut', null, null]);
    expect(tag(at(rows, UNKNOWN.symbol))).toEqual(['unknown', null, null]);
    expect(rows.map((r) => r._bucket)).toEqual(['close', 'close', 'close', 'close', 'otm', 'fut', 'unknown']);
  });

  it('a changed leg takes its partners to Not known, never OTM, with no labels', () => {
    const book = pairBook().map((r) => (r.symbol === FURTHER_PUT ? { ...r, qty: -100 } : r));
    const rows = expiry(PAIR_LEGS, book);
    for (const sym of [DEEP_PUT, FURTHER_PUT, FUTURE]) expect(tag(at(rows, sym))).toEqual(['unknown', null, null]);
    expect(at(rows, NEAR_CALL)._closeId).toBe('C1');
    expect(rows.some((r) => r._bucket === 'otm')).toBe(false);
  });

  it('a partner gone from the book leaves the rest Not known', () => {
    const rows = expiry(PAIR_LEGS, pairBook().filter((r) => r.symbol !== FUTURE));
    for (const sym of [DEEP_PUT, FURTHER_PUT]) expect(tag(at(rows, sym))).toEqual(['unknown', null, null]);
  });

  it('a leg to close with no lot size stays under To close and is counted', () => {
    const legs = [{ ...PAIR_LEGS[0], lots: null }];
    const bands = planToBandRows(pairPlan(legs), bookOf(legs), bookOf(legs));
    const [row] = planToExpiryRows(bands);
    expect(row._toClose).toBeNull();
    expect(tag(row)).toEqual(['close', 'C1', null]);
    expect(planCloseCount(bands)).toBe(1);
  });

  it('two segments share one set of headings and one run of numbers', () => {
    const eq = legOf('NIFTY26DEC25000PE', { underlying: 'NIFTY', qty: -50, lots: -1, needs_close: true, residual_qty: -50 });
    eq.leg_key = 'ZG####|NFO|NIFTY26DEC25000PE|NRML';
    const plan = { exchanges: [...pairPlan().exchanges, { exchange: 'NFO', status: 'ok', legs: [eq] }] };
    const book = [...pairBook(), ...bookOf([eq])];
    const rows = planToExpiryRows(planToBandRows(plan, book, book));
    expect(bucketHeads(rows, true).filter(Boolean)).toEqual(['close']);
    expect(rows.map((r) => r._closeId).filter(Boolean).sort()).toEqual(['C1', 'C2', 'C3']);
  });

  it('a position outside the plan is Not known in Paired, not among rows to close', () => {
    const extra = { symbol: 'CRUDEOIL27FEB6000CE', account: PAIR_ACCOUNT, qty: -100, source: 'live', kind: 'opt' };
    const rows = paired(PAIR_LEGS, [...pairBook(), extra]);
    expect(tag(at(rows, extra.symbol))).toEqual(['unknown', null, null]);
    expect(rows.at(-1).symbol).toBe(extra.symbol);
  });

  it('headings mark the first row of each bucket; none when turned off', () => {
    const rows = expiry([...PAIR_LEGS, OTM]);
    expect(bucketHeads(rows, true)).toEqual(['close', '', '', '', 'otm']);
    expect(bucketHeads(rows, false)).toEqual(['', '', '', '', '']);
  });
});

describe('heading and label help', () => {
  it('every bucket has a hint and popup text', () => {
    for (const bucket of Object.keys(BUCKET_LABEL)) {
      expect(BUCKET_HINT[bucket]).toBeTruthy();
      expect(bucketHelp(bucket, [{ _toCloseQty: 1, _segment: 'commodity' }])).toBeTruthy();
    }
  });

  it('To close explains commodity, equity or both', () => {
    const mcx = { _toCloseQty: -1, _segment: 'commodity' };
    const eq = { _toCloseQty: -1, _segment: 'equity' };
    expect(bucketHelp('close', [mcx])).toContain('commodity');
    expect(bucketHelp('close', [mcx])).not.toContain('equity option');
    expect(bucketHelp('close', [eq])).toContain('equity option');
    expect(bucketHelp('close', [mcx, eq])).toMatch(/commodity.*equity option/);
  });

  it('a label says what its id means, then the plan reason', () => {
    expect(labelHelp('C2', 'deep ITM')).toMatch(/^C2 .*manual close.*deep ITM$/);
    expect(labelHelp('N1')).toMatch(/^N1 .*paired opposite leg\.$/);
  });

  it('rows carry the plan reason, and none when unknown', () => {
    expect(at(expiry(), DEEP_PUT)._reason).toContain('unhedged');
    const book = pairBook().filter((r) => r.symbol !== FUTURE);
    expect(at(expiry(PAIR_LEGS, book), DEEP_PUT)._reason).toBe('');
  });
});
