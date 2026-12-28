import { describe, it, expect } from 'vitest';
import { INDEX_ROOTS, MCX_COMMODITIES, MCX_AGRI_COMMODITIES, CDS_CURRENCIES, BARE_UNDERLYINGS, isStockFoRoot } from '$lib/data/underlyingRoots.js';
import * as ru from '$lib/data/resolveUnderlying.js';
import { INDEX_ROOTS as dsIdx, decomposeSymbol } from '$lib/data/decomposeSymbol.js';

describe('one shared root registry', () => {
  it('resolveUnderlying and decomposeSymbol re-export the SAME sets', () => {
    expect(ru.MCX_COMMODITIES).toBe(MCX_COMMODITIES);
    expect(ru.CDS_CURRENCIES).toBe(CDS_CURRENCIES);
    expect(ru.MCX_AGRI_COMMODITIES).toBe(MCX_AGRI_COMMODITIES);
    expect(dsIdx).toBe(INDEX_ROOTS);
  });
  it('BARE_UNDERLYINGS is a superset of every root set', () => {
    for (const set of [INDEX_ROOTS, MCX_COMMODITIES, CDS_CURRENCIES]) for (const r of set) expect(BARE_UNDERLYINGS.has(r)).toBe(true);
    expect(BARE_UNDERLYINGS.has('NIFTYNXT50')).toBe(true);
    expect(BARE_UNDERLYINGS.has('RELIANCE')).toBe(false);
  });
  it('a new MCX root is bare and resolves as MCX in one edit', () => {
    expect(MCX_AGRI_COMMODITIES.size).toBeGreaterThan(0);
    for (const r of MCX_AGRI_COMMODITIES) expect(MCX_COMMODITIES.has(r)).toBe(true);
  });
  it('decomposeSymbol classifies an index root as idx', () => {
    expect(decomposeSymbol('BANKNIFTY').kind).toBe('idx');
  });
});

describe('isStockFoRoot (#140)', () => {
  it('is true for stocks only', () => {
    expect(isStockFoRoot('RELIANCE')).toBe(true);
    for (const r of ['NIFTY', 'SENSEX', 'NIFTYNXT50', 'SENSEX50', 'GOLD', 'USDINR', '']) {
      expect(isStockFoRoot(r)).toBe(false);
    }
  });
});
