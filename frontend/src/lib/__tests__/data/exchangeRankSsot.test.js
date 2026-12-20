import { describe, it, expect } from 'vitest';
// @ts-ignore
import arbSrc from '$lib/data/symbolStoreArbitration.js?raw';
import exchangeRegistry from '$lib/generated/exchanges.json';
import { exchangeRank, isKnownExchange } from '$lib/data/exchangeSegment.js';
import { pickAnchorExchange } from '$lib/data/anchorQuoteKey.js';
import { isDemotedExchangeWrite } from '$lib/data/symbolStoreArbitration.js';
import { _buildIndexes, getInstrument } from '$lib/data/instruments.js';

describe('exchangeRank — one SSOT', () => {
  it('follows registry order, case-insensitive, null-safe', () => {
    exchangeRegistry.all_exchanges.forEach((c, i) => {
      expect(exchangeRank(c)).toBe(i);
      expect(exchangeRank(c.toLowerCase())).toBe(i);
    });
    expect(exchangeRank('MCX')).toBeLessThan(exchangeRank('NCO'));
  });
  it('unknown / blank ranks last, consistently', () => {
    const last = exchangeRegistry.all_exchanges.length;
    for (const v of ['XYZ', '', null, undefined]) expect(exchangeRank(v)).toBe(last);
    expect(isKnownExchange('XYZ')).toBe(false);
    expect(isKnownExchange('nco')).toBe(true);
  });
  it('anchorQuoteKey prefers registered over unknown', () => {
    expect(pickAnchorExchange(['XYZ', 'NCO'])).toBe('NCO');
    expect(pickAnchorExchange(['NCO', 'MCX'])).toBe('MCX');
  });
  it('arbitration never demotes an unknown exchange', () => {
    expect(isDemotedExchangeWrite('XYZ', 'MCX')).toBe(false);
    expect(isDemotedExchangeWrite('NCO', 'XYZ')).toBe(false);
    expect(isDemotedExchangeWrite('NCO', 'MCX')).toBe(true);
  });
});

describe('demotion classes come from the generated registry', () => {
  it('registry exposes the three classes and the guard honours each', () => {
    expect(exchangeRegistry.demotion_classes).toEqual([['NFO', 'BFO'], ['CDS', 'BCD'], ['MCX', 'NCO']]);
    expect(isDemotedExchangeWrite('BFO', 'NFO')).toBe(true);
    expect(isDemotedExchangeWrite('BCD', 'CDS')).toBe(true);
    expect(isDemotedExchangeWrite('NFO', 'BFO')).toBe(false);
    expect(isDemotedExchangeWrite('BSE', 'NSE')).toBe(false);
    expect(isDemotedExchangeWrite('NFO', 'MCX')).toBe(false);
  });
  it('symbolStoreArbitration has no hand-kept class list', () => {
    const src = arbSrc;
    expect(src).toContain('exchangeRegistry.demotion_classes');
    expect(src).not.toMatch(/new Set\(\['NFO', 'BFO'\]\)/);
  });
});

describe('instruments byTradingsymbol is feed-order independent', () => {
  const mcx = { s: 'GOLD27FEBFUT', e: 'MCX', t: 'FUT', x: '2099-02-26', ls: 100, ts: 1 };
  const nco = { s: 'GOLD27FEBFUT', e: 'NCO', t: 'FUT', x: '2099-02-26', ls: 1, ts: 1 };
  it('NCO before MCX still resolves to MCX', () => {
    _buildIndexes([nco, mcx]);
    expect(getInstrument('GOLD27FEBFUT').e).toBe('MCX');
    expect(getInstrument('GOLD27FEBFUT').ls).toBe(100);
  });
  it('MCX before NCO still resolves to MCX', () => {
    _buildIndexes([mcx, nco]);
    expect(getInstrument('GOLD27FEBFUT').e).toBe('MCX');
  });
});
