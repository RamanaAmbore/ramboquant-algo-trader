import { describe, it, expect } from 'vitest';
import { withEstMark, estTip, resolveEstimated, rowPriceEstimated, setEstSnapReader, navSessionEstimated, EST_TIP } from '$lib/data/priceEstimate.js';
import { computeSymbolMerge } from '$lib/data/symbolStoreArbitration.js';

describe('withEstMark', () => {
  it('appends one * only when estimated', () => {
    expect(withEstMark('101.50', true)).toBe('101.50*');
    expect(withEstMark('101.50', false)).toBe('101.50');
    expect(withEstMark('101.50', undefined)).toBe('101.50');
  });
  it('never doubles with the FX-missing marker and never marks blanks', () => {
    expect(withEstMark('₹1.2K*', true)).toBe('₹1.2K*');
    expect(withEstMark('—', true)).toBe('—');
    expect(withEstMark('', true)).toBe('');
    expect(withEstMark(null, true)).toBe(null);
  });
});

describe('estTip', () => {
  it('adds the estimate text, keeps a base tooltip', () => {
    expect(estTip(true)).toBe(EST_TIP);
    expect(estTip(true, 'Chg')).toContain('Chg');
    expect(estTip(false, 'Chg')).toBe('Chg');
    expect(estTip(false)).toBeNull();
  });
});

describe('resolveEstimated / rowPriceEstimated', () => {
  it('store snapshot wins when it holds a price; row flag is the fallback', () => {
    expect(resolveEstimated({ ltp: 1, price_estimated: false }, true)).toBe(false);
    expect(resolveEstimated({ ltp: 1, price_estimated: true }, false)).toBe(true);
    expect(resolveEstimated(null, true)).toBe(true);
    expect(resolveEstimated({}, true)).toBe(true);
  });
  it('reads the registered store snapshot by quote symbol and clears on a new price after the open', () => {
    /** @type {Record<string, any>} */
    const store = {};
    const put = (sym, f, ts) => { store[sym] = computeSymbolMerge(store[sym], f, ts, { now: 10, boundaryMs: 0 }).next; };
    setEstSnapReader((sym) => store[sym] ?? null);
    put('TCS', { ltp: 100, price_estimated: true }, { ltp_ts: 0, snapshot_ts: 1 });
    expect(rowPriceEstimated({ tradingsymbol: 'tcs', price_estimated: false })).toBe(true);
    store.TCS = computeSymbolMerge(store.TCS, { ltp: 101 }, { ltp_ts: 5 }, { now: 10, boundaryMs: 0, exchangeOpen: true }).next;
    expect(rowPriceEstimated({ tradingsymbol: 'TCS', price_estimated: true })).toBe(false);
    expect(rowPriceEstimated({ tradingsymbol: 'UNKNOWN', price_estimated: true })).toBe(true);
  });
  it('a non-live synthetic row uses only its own flag', () => {
    expect(rowPriceEstimated({ tradingsymbol: 'TCS', _nonLiveMode: 'sim', price_estimated: false })).toBe(false);
  });
});

describe('navSessionEstimated', () => {
  const rows = [{ as_of_date: '2026-12-23', price_estimated: false }, { as_of_date: '2026-12-24', price_estimated: true }];
  it('matches the current session row only', () => {
    expect(navSessionEstimated(rows, '2026-12-24')).toBe(true);
    expect(navSessionEstimated(rows, '2026-12-23')).toBe(false);
    expect(navSessionEstimated(rows, '2026-12-25')).toBe(false);
    expect(navSessionEstimated(null, '2026-12-24')).toBe(false);
  });
});
