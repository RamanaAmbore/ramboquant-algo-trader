import { describe, it, expect } from 'vitest';
import { usesVirtualRoot, isFOExchange } from '$lib/data/exchangeSegment.js';
import { buildUnderlyingSpotPairs } from '$lib/data/resolveUnderlying.js';
import exchangeRegistry from '$lib/generated/exchanges.json';

describe('usesVirtualRoot / isFOExchange', () => {
  it('virtual roots are MCX and CDS only, case-insensitive, null-safe', () => {
    expect(usesVirtualRoot('MCX')).toBe(true);
    expect(usesVirtualRoot('cds')).toBe(true);
    for (const e of ['NSE', 'NFO', 'BFO', 'NCO', 'BCD', '', null, undefined]) expect(usesVirtualRoot(e)).toBe(false);
  });
  it('isFOExchange mirrors the registry fo_exchanges', () => {
    for (const e of exchangeRegistry.fo_exchanges) expect(isFOExchange(e.toLowerCase())).toBe(true);
    expect(isFOExchange('NSE')).toBe(false);
    expect(isFOExchange(null)).toBe(false);
  });
});

describe('buildUnderlyingSpotPairs', () => {
  const fut = (u) => (u === 'GOLD' ? { e: 'MCX', s: 'GOLD26DECFUT' } : null);
  const exch = (s) => (s === 'GOLD27FEBFUT' ? ['NCO', 'MCX'] : []);
  it('dedupes roots, adds one __ANCHOR per anchor on its own best exchange', () => {
    const pairs = buildUnderlyingSpotPairs({
      roots: ['NIFTY', 'NIFTY', 'GOLD'],
      anchors: [{ anchor: 'gold27febfut', fallbackExchange: 'MCX' }, { anchor: 'GOLD27FEBFUT' }],
      findNearestFuture: fut, listExchangesForSymbol: exch,
    });
    expect(pairs.filter((p) => p.root === 'NIFTY')).toHaveLength(1);
    const anchor = pairs.filter((p) => p.root.endsWith('__ANCHOR'));
    expect(anchor).toEqual([{ root: 'GOLD27FEBFUT__ANCHOR', quoteKey: 'MCX:GOLD27FEBFUT' }]);
  });
  it('skips an anchor already targeted by a root pair', () => {
    const pairs = buildUnderlyingSpotPairs({
      roots: ['GOLD'], anchors: [{ anchor: 'GOLD26DECFUT' }],
      findNearestFuture: fut, listExchangesForSymbol: () => ['MCX'],
    });
    expect(pairs.some((p) => p.root.endsWith('__ANCHOR'))).toBe(false);
  });
});
