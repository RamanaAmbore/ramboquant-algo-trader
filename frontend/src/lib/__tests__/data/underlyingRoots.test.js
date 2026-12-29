import { describe, it, expect } from 'vitest';
import { INDEX_ROOTS, MCX_COMMODITIES, MCX_ALL_ROOTS, MCX_AGRI_COMMODITIES, CDS_CURRENCIES, BARE_UNDERLYINGS, isStockFoRoot } from '$lib/data/underlyingRoots.js';
// @ts-ignore
import { readFileSync } from 'node:fs';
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
    for (const r of MCX_AGRI_COMMODITIES) expect(MCX_ALL_ROOTS.has(r)).toBe(true);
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

// The backend classification set is the authority (#94).
const PY = readFileSync(new URL('../../../../../backend/api/algo/derivatives_symbols.py', import.meta.url), 'utf8');
const BLOCK = PY.match(/_MCX_COMMODITIES = frozenset\(\{([\s\S]*?)\}\)/)?.[1] ?? '';
const names = (/** @type {string} */ src) => [...src.matchAll(/"([A-Z]+)"/g)].map((m) => m[1]).sort();

describe('MCX sets match the backend (#94)', () => {
  it('MCX_ALL_ROOTS equals _MCX_COMMODITIES', () => {
    expect(names(BLOCK).length).toBeGreaterThan(20);
    expect([...MCX_ALL_ROOTS].sort()).toEqual(names(BLOCK));
  });
  it('MCX_AGRI_COMMODITIES equals its Agri block', () => {
    expect([...MCX_AGRI_COMMODITIES].sort()).toEqual(names(BLOCK.split('# Agri')[1] ?? ''));
  });
  it('a mini or agri root is bare, MCX, and never a stock', () => {
    for (const r of ['ZINCMINI', 'KAPAS', 'RBDPMOLEIN']) {
      expect(BARE_UNDERLYINGS.has(r)).toBe(true);
      expect(isStockFoRoot(r)).toBe(false);
      expect(ru.resolveUnderlying(r, () => ({ s: `${r}26DECFUT`, e: 'MCX' }))?.quoteKey).toBe(`MCX:${r}26DECFUT`);
    }
  });
});
