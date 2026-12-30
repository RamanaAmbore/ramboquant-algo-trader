/**
 * Day P&L through the REAL selector (bookRows.selectHolding / selectPosition /
 * sumRows / totalsBy). Replaces the holdingsDayPnlStore / positionsDayPnlStore
 * files, which tested local copies of stores removed by #187.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { selectHolding, selectPosition, sumRows, totalsBy } from '$lib/data/bookRows.js';
// The cold-start guard reads portfolioStore itself (its rune module cannot be
// imported under Vitest).
// @ts-ignore — Vite raw-import suffix has no TS module declaration here.
import portfolioStoreSrc from '$lib/data/portfolioStore.svelte.js?raw';

// Rows take the tick only while their exchange is open, so the clock is pinned.
// Wednesday 30 Sept 2026: 11:00 IST is inside the session, 20:00 IST after it.
const OPEN_AT = new Date('2026-09-30T05:30:00Z');
const CLOSED_AT = new Date('2026-09-30T14:30:00Z');
beforeEach(() => { vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(OPEN_AT); });
afterEach(() => { vi.useRealTimers(); });

const hold = (o = {}) => ({ account: 'A1', tradingsymbol: 'RELIANCE', quantity: 10, opening_quantity: 10,
  average_price: 2400, prev_close: 2500, last_price: 2510, day_change_val: 100, pnl: 1100, ...o });
const day = (h, tick = null) => selectHolding(h, tick)._day_pnl;

describe('holdings Day P&L: (ltp - prev_close) x remaining quantity', () => {
  it('the tick wins over last_price', () => expect(day(hold(), 2520)).toBeCloseTo(200));
  it('no tick, or a zero tick, uses last_price', () => {
    expect(day(hold())).toBeCloseTo(100);
    expect(day(hold(), 0)).toBeCloseTo(100);
  });
  it('uses quantity, never opening_quantity, after a partial sale', () =>
    expect(day(hold({ quantity: 50, opening_quantity: 100, prev_close: 150, last_price: 200 }), 200)).toBeCloseTo(2500));
  it('no prev_close: the broker figure, moved by the tick since the poll', () => {
    expect(day(hold({ prev_close: 0, day_change_val: 150 }))).toBe(150);
    expect(day(hold({ prev_close: 0, day_change_val: 150 }), 2520)).toBeCloseTo(250);
  });
  it('quantity 0 keeps the broker figure', () => expect(day(hold({ quantity: 0, day_change_val: 200 }), 2520)).toBe(200));
  it('a price resting on prev_close (post-settlement) keeps the broker figure', () => {
    expect(day(hold({ last_price: 2500.003, day_change_val: 0 }), 2500.003)).toBe(0);
    expect(day(hold({ last_price: 2500.01, day_change_val: 0 }), 2500.01)).toBeCloseTo(0.1);
  });
  it('close_price / ohlc.close are not read', () =>
    expect(day(hold({ close_price: 1, ohlc: { close: 2 } }), 2520)).toBeCloseTo(200));
});

describe('holdings Day P&L after the close: the tick is ignored', () => {
  beforeEach(() => { vi.setSystemTime(CLOSED_AT); });
  it('uses the polled last_price', () => expect(day(hold(), 2520)).toBeCloseTo(100));
  it('no prev_close: the broker figure, unmoved', () =>
    expect(day(hold({ prev_close: 0, day_change_val: 150 }), 2520)).toBe(150));
});

const pos = (o = {}) => ({ account: 'A1', tradingsymbol: 'NIFTY26DECFUT', quantity: 10, overnight_quantity: 10,
  average_price: 1000, last_price: 1010, prev_close: 1000, pnl: 100, prev_settlement_pnl: 0, ...o });

describe('positions Day P&L: poll-only baseline diff', () => {
  it('pnl minus the previous settlement, whatever the tick says', () => {
    expect(selectPosition(pos(), 1010)._day_pnl).toBe(100);
    expect(selectPosition(pos(), 5000)._day_pnl).toBe(100);
    expect(selectPosition(pos({ prev_settlement_pnl: 40 }))._day_pnl).toBe(60);
  });
  it('a short position and a position opened today', () => {
    expect(selectPosition(pos({ quantity: -5, overnight_quantity: -5, pnl: 100 }))._day_pnl).toBe(100);
    expect(selectPosition(pos({ overnight_quantity: 0, prev_settlement_pnl: null, pnl: 50 }))._day_pnl).toBe(50);
  });
});

describe('totals over selected rows', () => {
  // Built inside the test: the rows must be selected under the pinned clock.
  const build = () => [
    selectHolding(hold(), 2520),
    selectHolding(hold({ account: 'A2', quantity: 3 }), 2510),
    selectHolding(hold({ tradingsymbol: 'HDFC', prev_close: 3000, last_price: 2970, quantity: 5 })),
  ];
  it('sum of the rows, and by account', () => {
    const rows = build();
    expect(sumRows(rows).day_pnl).toBeCloseTo(200 + 30 - 150);
    expect(totalsBy(rows).A1.day_pnl).toBeCloseTo(50);
    expect(totalsBy(rows).A2.day_pnl).toBeCloseTo(30);
  });
  it('empty book: zero rows counted', () => expect(sumRows([]).count).toBe(0));
});

describe('portfolioStore cold start: Day P&L is null, never 0', () => {
  it('the empty shapes carry null totals', () => {
    expect(portfolioStoreSrc).toMatch(/const _EMPTY_POSITIONS = \{[\s\S]*?total:\s*\{ day_pnl: null/);
    expect(portfolioStoreSrc).toMatch(/const _EMPTY_HOLDINGS = \{ total: null/);
  });
});
