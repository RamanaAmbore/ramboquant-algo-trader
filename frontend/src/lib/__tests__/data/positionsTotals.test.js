import { describe, it, expect } from 'vitest';
// @ts-ignore
import perfSrc from '../../PerformancePage.svelte?raw';
// @ts-ignore
import mpSrc from '../../MarketPulse.svelte?raw';
import {
  perfRowKey, positionsTotalsRow, positionsPnlPct, summaryTotalFromBody, navRowHasData,
} from '$lib/data/positionsTotals.js';
import {
  aggregateDayPnlForPositions, baseDayPnlForPosition, positionsLifetimePnlByAccount, navTotalRow,
} from '$lib/data/nav.js';

const open = (o) => ({ account: 'ZG####', tradingsymbol: 'NIFTY26DEC24000CE', product: 'NRML',
  quantity: 50, overnight_quantity: 50, average_price: 100, prev_close: 110, last_price: 120,
  pnl: 1000, realised: 0, unrealised: 1000, day_change_val: 500, prev_settlement_pnl: 500, ...o });
const FIX = [
  open({}),
  open({ product: 'MIS', quantity: 25, overnight_quantity: 0, pnl: 200, prev_settlement_pnl: null, day_change_val: 200 }),
  open({ tradingsymbol: 'INFY', product: 'CNC', quantity: 10, average_price: 1500, prev_close: 1490, last_price: 1500, pnl: 100, prev_settlement_pnl: 0, day_change_val: 100 }),
  open({ tradingsymbol: 'OLD', quantity: 0, overnight_quantity: 0, average_price: 0, prev_close: 0, pnl: 300, realised: 300, unrealised: 0, prev_settlement_pnl: null, day_change_val: 0 }),
  open({ tradingsymbol: 'GAP', account: 'ZJ####', baseline_stale: true, prev_settlement_pnl: null, pnl: 900, day_change_val: 0 }),
];

describe('perfRowKey', () => {
  it('two products of one symbol get distinct keys', () => {
    const keys = FIX.map(perfRowKey);
    expect(new Set(keys).size).toBe(keys.length);
    expect(perfRowKey({ account: 'A', tradingsymbol: 'X', product: 'MIS' })).not.toBe(
      perfRowKey({ account: 'A', tradingsymbol: 'X', product: 'NRML' }));
  });
  it('holdings (no product) and account-only rows keep stable keys', () => {
    expect(perfRowKey({ account: 'A', tradingsymbol: 'X' })).toBe('A|X');
    expect(perfRowKey({ account: 'TOTAL' })).toBe('TOTAL');
    expect(perfRowKey(null)).toBeNull();
  });
});

describe('positionsTotalsRow parity with store math', () => {
  it('falls back to local sums equal to the store formulas', () => {
    const t = positionsTotalsRow(FIX);
    expect(t.day_change_val).toBeCloseTo(aggregateDayPnlForPositions(FIX), 6);
    const by = positionsLifetimePnlByAccount(FIX);
    expect(t.pnl).toBeCloseTo(Object.values(by).reduce((a, b) => a + b, 0), 6);
    expect(t.day_change_val).toBeCloseTo(FIX.reduce((s, r) => s + baseDayPnlForPosition(r), 0), 6);
  });
  it('store-provided totals win over the local sum', () => {
    const t = positionsTotalsRow(FIX, { dayPnlTotal: 42, lifetimePnlTotal: -7 });
    expect(t.day_change_val).toBe(42);
    expect(t.pnl).toBe(-7);
  });
  it('null store values fall back; flags baseline_stale count', () => {
    const t = positionsTotalsRow(FIX, { dayPnlTotal: null, lifetimePnlTotal: null });
    expect(t.pnl).toBe(1000 + 200 + 100 + 300 + 900);
    expect(t._baselineStaleCount).toBe(1);
  });
  it('empty rows → null; account subset scopes the sums', () => {
    expect(positionsTotalsRow([])).toBeNull();
    const zg = FIX.filter((r) => r.account === 'ZG####');
    expect(positionsTotalsRow(zg).pnl).toBe(1600);
  });
});

describe('P&L % / Chg % rule', () => {
  it('flat rows excluded from both numerator and denominator; null with no basis', () => {
    const rows = [open({ pnl: 100, average_price: 10, quantity: 10 }), open({ tradingsymbol: 'F', quantity: 0, average_price: 0, pnl: 5000 })];
    expect(positionsPnlPct(rows)).toBeCloseTo(100, 6);
    expect(positionsPnlPct([open({ quantity: 0, average_price: 0, pnl: 9 })])).toBeNull();
    expect(positionsTotalsRow([open({ quantity: 0, average_price: 0, pnl: 9, prev_close: 0 })]).pnl_percentage).toBeNull();
  });
  it('Chg % null (not 0) when no prev market value', () => {
    const t = positionsTotalsRow([open({ quantity: 0, average_price: 0, prev_close: 0, overnight_quantity: 1 })]);
    expect(t.day_change_percentage).toBeNull();
  });
});

describe('summaryTotalFromBody (filtered summary keeps a TOTAL)', () => {
  it('positions', () => {
    const t = summaryTotalFromBody('positions', [
      { account: 'A', pnl: 10, day_change_val: 5, day_prev_val: 100 },
      { account: 'B', pnl: 20, day_change_val: 5, day_prev_val: 100 }]);
    expect(t).toHaveLength(1);
    expect(t[0]).toMatchObject({ account: 'TOTAL', pnl: 30, day_change_val: 10, day_prev_val: 200 });
    expect(t[0].day_change_percentage).toBeCloseTo(5, 6);
  });
  it('holdings', () => {
    const t = summaryTotalFromBody('holdings', [{ account: 'A', inv_val: 100, cur_val: 110, pnl: 10, day_change_val: 10 }]);
    expect(t[0].pnl_percentage).toBeCloseTo(10, 6);
    expect(t[0].day_change_percentage).toBeCloseTo(10, 6);
  });
  it('empty body → []', () => { expect(summaryTotalFromBody('positions', [])).toEqual([]); });
});

describe('NAV helpers', () => {
  it('navRowHasData: all-zero Dhan/Groww row has no data', () => {
    expect(navRowHasData({ nav_cash: 0, nav_positions: 0, holdings_mtm: 0, nav: 0 })).toBe(false);
    expect(navRowHasData({ nav_cash: 5, nav_positions: 0, holdings_mtm: 0, nav: 5 })).toBe(true);
    expect(navRowHasData(null)).toBe(false);
  });
  it('navTotalRow tolerates a missing cash/pos_m2m (no NaN)', () => {
    const t = navTotalRow([{ account: 'A', holdings_mtm: 1, nav: 2 }, { account: 'B', cash: 3, pos_m2m: 4, holdings_mtm: 5, nav: 6 }]);
    expect(t.cash).toBe(3);
    expect(t.pos_m2m).toBe(4);
    expect(Number.isNaN(t.nav)).toBe(false);
  });
});

describe('PerformancePage source guards', () => {
  const src = perfSrc;
  it('applyAccountFilter sources totals from the shared stores', () => {
    const body = src.slice(src.indexOf('function applyAccountFilter'));
    expect(body).toContain('positionsDayPnlStore.filteredTotal');
    expect(body).toContain('_storeLifetimePnl');
    expect(body).toContain('positionsTotalsRow(');
  });
  it('row identity includes product via perfRowKey everywhere', () => {
    expect(src).not.toMatch(/`\$\{r\.account\}\|\$\{r\.tradingsymbol\}`/);
    expect(src).toContain('getRowId: ({ data }) => perfRowKey(data)');
  });
  it('uses the shared country helpers, not inline accountCountry compares', () => {
    expect(src).toContain('isCountryNarrowed(');
    expect(src).toContain('accountInCountry(');
    const mp = mpSrc;
    expect(mp).toContain('isCountryNarrowed(');
    expect(mp).not.toContain('accountCountry(');
  });
  it('NAV grid relabelled; positions fetch failure surfaced', () => {
    expect(src).toContain("'Cash (net of premium)'");
    expect(src).toContain('Positions refresh failed');
    expect(src).toContain('navErrors');
  });
});

import { holdingsTotalsRow } from '$lib/data/positionsTotals.js';
import { holdingDayPnl } from '$lib/data/nav.js';

describe('holdingsTotalsRow', () => {
  const rows = [
    { account: 'A', tradingsymbol: 'X', quantity: 10, last_price: 110, prev_close: 100, day_change_val: 0, pnl: 150, cur_val: 1100, inv_val: 950 },
    { account: 'B', tradingsymbol: 'Y', quantity: 5, last_price: 0, prev_close: 0, day_change_val: 20, pnl: 50, cur_val: 500, inv_val: 450 },
  ];
  it('TOTAL day P&L is the sum of holdingDayPnl of each row (rows add up)', () => {
    const t = holdingsTotalsRow(rows);
    expect(t.day_change_val).toBe(rows.reduce((s, r) => s + holdingDayPnl(r), 0));
    expect(t.day_change_val).toBe(120);
    expect(t.pnl).toBe(200);
    expect(t.pnl_percentage).toBeCloseTo((200 / 1400) * 100);
  });
  it('percent is null (never 0) with no cost basis, and null for empty rows', () => {
    expect(holdingsTotalsRow([])).toBeNull();
    const t = holdingsTotalsRow([{ quantity: 1, pnl: 0, cur_val: 0, inv_val: 0, day_change_val: 0 }]);
    expect(t.pnl_percentage).toBeNull();
    expect(t.day_change_percentage).toBeNull();
  });
});
