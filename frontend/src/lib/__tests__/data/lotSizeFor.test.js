/**
 * issue 187 — one lot-size rule: instruments-cache `ls`, else the row's `lot_size`,
 * else 0 (unknown). Never 1.
 */
import { describe, it, expect } from 'vitest';
import { lotSizeFrom } from '$lib/data/lotSize.js';
import { lotSizeFor, _buildIndexes } from '$lib/data/instruments.js';
import { resolveRequestQty, lotsFromContracts, LOT_UNRESOLVED_MSG } from '$lib/order/lotQty.js';

describe('lotSizeFrom — precedence', () => {
  it('cache ls wins over the row when they disagree', () => {
    expect(lotSizeFrom({ ls: 75 }, { lot_size: 50 })).toBe(75);
  });
  it('row lot_size covers a cache miss', () => {
    expect(lotSizeFrom(null, { lot_size: 100 })).toBe(100);
    expect(lotSizeFrom({ ls: 0 }, { lot_size: 100 })).toBe(100);
  });
  it('unknown is 0, never 1', () => {
    for (const [i, r] of /** @type {Array<[any, any]>} */ ([[null, null], [{}, {}], [{ ls: null }, { lot_size: null }], [{ ls: -5 }, { lot_size: 'x' }]])) {
      expect(lotSizeFrom(i, r)).toBe(0);
    }
  });
});

describe('lotSizeFor(symbol, row) reads the live instruments cache', () => {
  it('returns the cached lot size, falls back to the row, else 0', () => {
    _buildIndexes([{ s: 'NIFTY26JANFUT', e: 'NFO', t: 'FUT', ls: 75, x: '2026-01-29' }]);
    expect(lotSizeFor('nifty26janfut', { lot_size: 1 })).toBe(75);
    expect(lotSizeFor('UNKNOWN26JANFUT', { lot_size: 25 })).toBe(25);
    expect(lotSizeFor('UNKNOWN26JANFUT')).toBe(0);
  });
});

describe('order sizing with an unknown lot size', () => {
  it('a lots-only cash leg with no lot size at all is blocked, not sized at 1', () => {
    const r = resolveRequestQty({ symbol: 'INFY', exchange: 'NSE', lots: 3, lotSize: 0 });
    expect(r).toMatchObject({ ok: false, quantity: 0, error: LOT_UNRESOLVED_MSG });
  });
  it('a lots-only cash leg takes the instrument row size', () => {
    expect(resolveRequestQty({ symbol: 'INFY', exchange: 'NSE', lots: 3, instrumentLs: 1 }))
      .toMatchObject({ ok: true, quantity: 3 });
  });
  it('F&O never sizes from the leg claim when the instrument row is missing', () => {
    const r = resolveRequestQty({ symbol: 'NIFTY26JANFUT', exchange: 'NFO', instrumentLs: 0, lotSize: 75, lots: 1 });
    expect(r.ok).toBe(false);
  });
  it('lotsFromContracts is 0 (unknown) without a lot size', () => {
    expect(lotsFromContracts(150, 0)).toBe(0);
  });
});
