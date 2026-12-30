/**
 * issue 187 — one lot-size rule: instruments-cache `ls`, else the row's `lot_size`,
 * else 0 (unknown). Never 1.
 */
// @ts-ignore
import otSrc from '../../order/OrderTicket.svelte?raw';
// @ts-ignore
import spSrc from '../../SymbolPanel.svelte?raw';
// @ts-ignore
import chainSrc from '../../order/OptionChainTab.svelte?raw';
// @ts-ignore
import perfSrc from '../../PerformancePage.svelte?raw';
// @ts-ignore
import derivSrc from '../../../routes/(algo)/admin/derivatives/+page.svelte?raw';
// @ts-ignore
import mathSrc from '$lib/data/derivativesMath.js?raw';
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

// Order-sizing sites (#187): a lot size that is not known is 0 and blocks; a
// guessed 1 sizes an order lot_size times too large.
describe('order-sizing sites read the one lot rule', () => {
  const FILES = {
    OrderTicket: otSrc, SymbolPanel: spSrc, OptionChainTab: chainSrc,
    PerformancePage: perfSrc, derivativesPage: derivSrc, derivativesMath: mathSrc,
  };
  for (const [name, src] of Object.entries(FILES)) {
    it(`${name}: uses lotSizeFor / lotSizeFrom and never falls back to 1`, () => {
      if (name !== 'SymbolPanel') expect(src).toMatch(/lotSizeFo?r(om)?\(/);
      expect(src).not.toMatch(/(?:\bls|lot_size|lotSize)\)?\s*(?:\|\||\?\?)\s*1\b/);
    });
  }
  it('a basket draft needs an F&O symbol with a known lot size; a real lot of 1 drafts', () => {
    expect(spSrc).toMatch(/_sharedDraftMode && Number\(leg\.lotSize\) > 0\s*&& \(isOptionSymbol/);
  });
});
