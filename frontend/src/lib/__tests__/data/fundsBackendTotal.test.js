/**
 * #76: cross-account funds figures read the backend TOTAL row of /api/funds.
 * The TOTAL here deliberately differs from the row sum, to prove the source.
 */
import { describe, it, expect } from 'vitest';
import {
  fundsTotalOf, totalForScope, buildFunds, fundsFor, sumMarginAvail, sumMarginTotal, sumLiveCashTotal,
} from '$lib/data/fundsAggregate.js';
import src from '$lib/data/marketDataStores.svelte.js?raw';

const ROWS = [
  { account: 'ZG1111', cash: 100, avail_margin: 200, used_margin: 50, collateral: 10, live_cash: 0 },
  { account: 'ZG2222', cash: 300, avail_margin: 400, used_margin: 70, collateral: 20, live_cash: 250 },
];
const TOTAL = { account: 'TOTAL', cash: 1000, avail_margin: 2000, used_margin: 500, collateral: 90,
  live_cash: 800, total_margin: 2500 };

describe('backend funds TOTAL', () => {
  it('is picked out of the payload rows', () => {
    expect(fundsTotalOf([...ROWS, TOTAL])).toBe(TOTAL);
    expect(fundsTotalOf(ROWS)).toBeNull();
    expect(fundsTotalOf(undefined)).toBeNull();
  });

  it('margin totals read TOTAL, and sum the rows when it is absent', () => {
    expect(sumMarginAvail(ROWS, TOTAL)).toBe(2000);
    expect(sumMarginTotal(ROWS, TOTAL)).toBe(2500);
    expect(sumMarginAvail(ROWS)).toBe(600);
    expect(sumMarginTotal(ROWS, null)).toBe(720);
    expect(sumMarginAvail(ROWS, { account: 'TOTAL', avail_margin: null })).toBe(600);
  });

  it('no account rows stays unknown even with a retained TOTAL', () => {
    expect(sumMarginAvail([], TOTAL)).toBeNull();
    expect(sumMarginTotal(null, TOTAL)).toBeNull();
    expect(totalForScope(TOTAL, [], [])).toBeNull();
  });

  it('live cash keeps the per-account cash fallback (no backend equivalent)', () => {
    expect(sumLiveCashTotal([...ROWS, TOTAL])).toBe(350);
  });

  it('live cash reads TOTAL when no row needs the cash fallback', () => {
    const all = [{ ...ROWS[0], live_cash: 90 }, ROWS[1]];
    expect(sumLiveCashTotal([...all, TOTAL], TOTAL)).toBe(800);
    expect(buildFunds(all, TOTAL).total.cash).toBe(800);
    // one row falls back to cash, or lacks live_cash: TOTAL would understate
    expect(sumLiveCashTotal(ROWS, TOTAL)).toBe(350);
    expect(sumLiveCashTotal([{ account: 'A', cash: 5 }, ROWS[1]], TOTAL)).toBe(255);
    expect(sumLiveCashTotal(all, { account: 'TOTAL', live_cash: null })).toBe(340);
    expect(sumLiveCashTotal(all)).toBe(340);
  });

  it('TOTAL applies only when the scope covers every funds row', () => {
    expect(totalForScope(TOTAL, ROWS, ['ZG1111', 'ZG2222', 'DH3333'])).toBe(TOTAL);
    expect(totalForScope(TOTAL, ROWS, ['ZG1111'])).toBeNull();
  });

  it('the ticket all-accounts entry reads TOTAL margins and takes STALE from the account rows', () => {
    const stale = [ROWS[0], { ...ROWS[1], account_stale: true }];
    expect(fundsFor(buildFunds(stale, TOTAL), 'TOTAL')).toMatchObject({
      avail_margin: 2000, used_margin: 500, collateral: 90, cash: 350, live_cash: 350, account_stale: true });
    expect(fundsFor(buildFunds(ROWS), 'TOTAL')).toMatchObject({ cash: 350, avail_margin: 600, account_stale: false });
  });

  it('fundsStore keeps the TOTAL row when it strips it from the value', () => {
    expect(src).toMatch(/if \(rows\.length\) _fundsTotal = fundsTotalOf\(r\.rows\);/);
  });
});
