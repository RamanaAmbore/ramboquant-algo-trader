import { describe, it, expect } from 'vitest';
import { resolveRowExchange } from '$lib/data/rowExchange.js';
import { kindExchangeFallback } from '$lib/data/countryMath.js';
import { _buildIndexes } from '$lib/data/instruments.js';

describe('resolveRowExchange — never a silent NFO guess', () => {
  it('the row own exchange wins, uppercased', () => {
    expect(resolveRowExchange({ exchange: 'mcx', tradingsymbol: 'X' })).toBe('MCX');
  });
  it('unresolved is the explicit empty string (not NFO/NSE)', () => {
    expect(resolveRowExchange({ tradingsymbol: 'NOSUCH26DECFUT' })).toBe('');
    expect(resolveRowExchange(null)).toBe('');
    expect(resolveRowExchange({}, '')).toBe('');
  });
  it('falls back to the instruments cache row', () => {
    _buildIndexes([{ s: 'CRUDEOIL26DECFUT', e: 'MCX', t: 'FUT', u: 'CRUDEOIL', ls: 100, ts: 1, x: '2026-12-20', k: 0 }]);
    expect(resolveRowExchange({ tradingsymbol: 'CRUDEOIL26DECFUT' })).toBe('MCX');
  });
});

describe('watchlist picker exchange comes from the registry-ordered fallback', () => {
  it('EQ -> a cash exchange, FUT/CE/PE -> NFO first', () => {
    expect(kindExchangeFallback(true, 'EQ')[0]).toBe('NSE');
    expect(kindExchangeFallback(false, 'FUT')[0]).toBe('NFO');
    expect(kindExchangeFallback(false, 'CE')[0]).toBe('NFO');
  });
});
