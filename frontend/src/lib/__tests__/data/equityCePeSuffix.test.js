import { describe, it, expect } from 'vitest';
import { parseSymbol } from '$lib/data/pulseUnified.js';
import { decomposeSymbol, isOptionSymbol, isFOSymbol, isFutureSymbol } from '$lib/data/decomposeSymbol.js';

const inst = (t, extra = {}) => () => ({ t, u: 'X', ...extra });

describe('equity tickers ending in CE/PE are never options', () => {
  it('parseSymbol trusts inst.t === EQ', () => {
    for (const s of ['RELIANCE', 'PRINCEPIPE', 'ACE']) {
      const p = parseSymbol(s, inst('EQ'));
      expect(p.opt_type).toBeNull();
      expect(p.kind).toBe('eq');
    }
  });
  it('parseSymbol with a real option row still resolves CE/PE', () => {
    expect(parseSymbol('NIFTY26DEC24000CE', inst('CE', { k: 24000 })).opt_type).toBe('CE');
    expect(parseSymbol('NIFTY26DEC24000PE', inst('PE', { k: 24000 })).kind).toBe('opt');
  });
  it('cache row of unknown type uses the digit-anchored suffix only', () => {
    expect(parseSymbol('RELIANCE', inst('')).opt_type).toBeNull();
    expect(parseSymbol('NIFTY26DEC24000PE', inst('')).opt_type).toBe('PE');
  });
  it('shared classifiers are digit-anchored', () => {
    expect(isOptionSymbol('RELIANCE')).toBe(false);
    expect(isOptionSymbol('NIFTY26DEC24000CE')).toBe(true);
    expect(isFOSymbol('PRINCEPIPE')).toBe(false);
    expect(isFutureSymbol('GOLDM26DECFUT')).toBe(true);
    expect(isFutureSymbol('SOFUT')).toBe(false);
  });
});

describe('decomposeSymbol handles & roots', () => {
  it('M&M futures and options', () => {
    expect(decomposeSymbol('M&M26DECFUT').root).toBe('M&M');
    expect(decomposeSymbol('M&MFIN26DECFUT').root).toBe('M&MFIN');
    const o = decomposeSymbol('M&M26DEC3000CE');
    expect(o.root).toBe('M&M');
    expect(o.optType).toBe('CE');
    expect(o.strike).toBe(3000);
  });
});
