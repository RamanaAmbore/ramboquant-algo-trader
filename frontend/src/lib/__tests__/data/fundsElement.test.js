/**
 * issue 187 — one funds element: cash = liveCashOf, margins, collateral,
 * utilisation and stale flag, per account and total.
 */
import { describe, it, expect } from 'vitest';
import { buildFunds, fundsFor } from '$lib/data/fundsAggregate.js';
// @ts-ignore - Vite raw-import suffix has no TS module declaration here.
import store from '$lib/data/portfolioStore.svelte.js?raw';
// @ts-ignore
import pill from '$lib/order/TicketFundsPill.svelte?raw';

const A = { account: 'ZG0001', cash: 900, live_cash: 400, avail_margin: 1000, used_margin: 500, collateral: 50 };
const B = { account: 'DH0002', cash: 200, live_cash: 0, avail_margin: 300, used_margin: 100, collateral: 0, account_stale: true };

describe('buildFunds', () => {
  it('returns null when no funds poll has landed (unknown, not 0)', () => {
    expect(buildFunds(null)).toBeNull();
    expect(buildFunds([])).toBeNull();
    expect(fundsFor(null, 'ZG0001')).toBeNull();
  });

  it('per account: cash is liveCashOf (live_cash, else cash)', () => {
    const f = buildFunds([A, B]);
    expect(f.byAccount.ZG0001).toMatchObject({ cash: 400, live_cash: 400, avail_margin: 1000, used_margin: 500, collateral: 50, totalMargin: 1500, account_stale: false });
    expect(f.byAccount.DH0002).toMatchObject({ cash: 200, account_stale: true });
  });

  it('total sums every account, stale ones included, and is flagged stale', () => {
    const t = buildFunds([A, B]).total;
    expect(t).toMatchObject({ cash: 600, live_cash: 600, avail_margin: 1300, used_margin: 600, totalMargin: 1900, account_stale: true });
    expect(t.utilPct).toBeCloseTo((600 / 1900) * 100);
  });

  it('total takes margins, total_margin and util_pct from the backend TOTAL row', () => {
    const t = buildFunds([A], { account: 'TOTAL', avail_margin: 7, used_margin: 3, collateral: 2, total_margin: 11, util_pct: 27 }).total;
    expect(t).toMatchObject({ avail_margin: 7, used_margin: 3, collateral: 2, totalMargin: 11, utilPct: 27, cash: 400 });
  });

  it('no margin capacity gives utilisation null, not 0', () => {
    const f = buildFunds([{ account: 'ZG0001', avail_margin: 0, used_margin: 0 }]);
    expect(f.byAccount.ZG0001.utilPct).toBeNull();
    expect(f.total.utilPct).toBeNull();
  });

  it('fundsFor picks one account case-insensitively, or TOTAL', () => {
    const f = buildFunds([A, B]);
    expect(fundsFor(f, 'zg0001').cash).toBe(400);
    expect(fundsFor(f, 'TOTAL').cash).toBe(600);
    expect(fundsFor(f, 'NOPE')).toBeNull();
  });
});

describe('portfolioStore / TicketFundsPill wiring', () => {
  it('a degraded funds poll does not freeze or zero the funds element', () => {
    expect(store).not.toMatch(/fundsDegraded/);
  });
  it('the margin / cash getters read the same aggregate', () => {
    expect(store).toMatch(/_fundsAgg\?\.total\.avail_margin/);
    expect(store).toMatch(/_fundsAgg\?\.total\.totalMargin/);
    expect(store).toMatch(/_fundsAgg\?\.total\.live_cash/);
  });
  it('the ticket pill reads portfolioStore.funds', () => {
    expect(pill).toMatch(/portfolioStore\.funds/);
  });
});
