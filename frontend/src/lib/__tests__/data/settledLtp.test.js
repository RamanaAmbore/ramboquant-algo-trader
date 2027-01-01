import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { settledBySymbol, applySettledLtp, openTicksOnly } from '$lib/data/settledLtp.js';
import { setServerMarketStatus, _resetMarketStatusForTests } from '$lib/marketHours.js';

// NSE shut, MCX trading.
beforeEach(() => setServerMarketStatus(/** @type {any} */ ({ nse_open: false, nfo_open: false, mcx_open: true, any_open: true, is_holiday: false })));
afterEach(() => { _resetMarketStatusForTests(); vi.useRealTimers(); });

const BOOK = [
  { tradingsymbol: 'AAA', exchange: 'NSE', last_price: 100 },
  { tradingsymbol: 'CRUDEOIL27JANFUT', exchange: 'MCX', last_price: 6000 },
  { tradingsymbol: 'COLD', exchange: 'NSE', last_price: 0 },
];
const row = (o) => ({ tradingsymbol: 'AAA', ltp: 120, close: 80, change: 40, change_pct: 50, ...o });

describe('settled price on a closed exchange (#187)', () => {
  const settled = settledBySymbol(BOOK);

  it('replaces a leftover LTP and its change with the book figures', () => {
    const r = row();
    applySettledLtp([r], settled);
    expect([r.ltp, r.change, r.change_pct]).toEqual([100, 20, 25]);
  });
  it('leaves an open-exchange row, a draft, a sim row and an unpriced symbol alone', () => {
    const rows = [
      row({ tradingsymbol: 'CRUDEOIL27JANFUT', ltp: 6100 }),
      row({ source: 'draft' }),
      row({ _nonLiveMode: 'sim' }),
      row({ tradingsymbol: 'COLD' }),
    ];
    applySettledLtp(rows, settled);
    expect(rows.map((r) => r.ltp)).toEqual([6100, 120, 120, 120]);
    expect(rows.map((r) => r.change_pct)).toEqual([50, 50, 50, 50]);
  });
  it('does not touch the change when the row already shows the settled price', () => {
    const r = row({ ltp: 100, change_pct: 1.5 });
    applySettledLtp([r], settled);
    expect(r.change_pct).toBe(1.5);
  });
  it('drops only closed book symbols from the tick map', () => {
    const snap = { AAA: 120, CRUDEOIL27JANFUT: 6100, OTHER: 5 };
    expect(openTicksOnly(snap, settled)).toEqual({ CRUDEOIL27JANFUT: 6100, OTHER: 5 });
    expect(snap.AAA).toBe(120);
  });
  it('returns the same map object when nothing is dropped', () => {
    const snap = { OTHER: 5 };
    expect(openTicksOnly(snap, settled)).toBe(snap);
  });
});
