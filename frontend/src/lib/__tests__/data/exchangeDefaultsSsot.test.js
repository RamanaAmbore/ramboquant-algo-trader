/** #82: fallback exchanges come from data/exchangeDefaults.js, never an inline literal. */
import { describe, it, expect } from 'vitest';
import { DEFAULT_FO_EXCHANGE, DEFAULT_CASH_EXCHANGE, DEFAULT_COMMODITY_EXCHANGE } from '$lib/data/exchangeDefaults.js';
import { draftEntryToPositionRow } from '$lib/data/draftRowMerge.js';
import { buildUnderlyingSpotPairs } from '$lib/data/resolveUnderlying.js';

const ALL_SRC = import.meta.glob(
  ['../../../**/*.svelte', '../../../**/*.js', '!../../../**/__tests__/**', '!../../../lib/generated/**'],
  { query: '?raw', import: 'default', eager: true },
);
const LITERAL_DEFAULT = /(\|\||\?\?)\s*['"](NFO|NSE|MCX)['"]/;

describe('exchange defaults', () => {
  it('values', () => {
    expect([DEFAULT_FO_EXCHANGE, DEFAULT_CASH_EXCHANGE, DEFAULT_COMMODITY_EXCHANGE]).toEqual(['NFO', 'NSE', 'MCX']);
  });

  it('a draft without an exchange is still F&O; its own exchange wins', () => {
    expect(draftEntryToPositionRow({ symbol: 'NIFTY26DECFUT', account: 'A', id: 1, qty: 1 }, () => null)?.exchange).toBe('NFO');
    expect(draftEntryToPositionRow({ symbol: 'CRUDEOIL26DECFUT', account: 'A', id: 2, qty: 1, exchange: 'MCX' }, () => null)?.exchange).toBe('MCX');
  });

  it('an anchor with no exchange still resolves on MCX (PositionStrip passes it bare)', () => {
    const [pair] = buildUnderlyingSpotPairs({
      roots: [], anchors: [{ anchor: 'GOLD27FEBFUT', fallbackExchange: undefined }],
      findNearestFuture: () => null, listExchangesForSymbol: () => [],
    });
    expect(pair.quoteKey).toBe('MCX:GOLD27FEBFUT');
  });

  it('no inline literal fallback is left in frontend source', () => {
    const offenders = Object.entries(ALL_SRC)
      .filter(([, src]) => String(src).split('\n').some((l) => !/^\s*(\/\/|\*)/.test(l) && LITERAL_DEFAULT.test(l)))
      .map(([p]) => p);
    expect(offenders).toEqual([]);
  });
});
