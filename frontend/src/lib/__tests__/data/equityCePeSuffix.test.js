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

import { symbolRoot, derivativeRoot } from '$lib/data/decomposeSymbol.js';

describe('symbolRoot / derivativeRoot', () => {
  it('handles & roots and every contract shape', () => {
    expect(symbolRoot('M&M26DECFUT')).toBe('M&M');
    expect(symbolRoot('M&MFIN26DEC300CE')).toBe('M&MFIN');
    expect(symbolRoot('NIFTY2640722700CE')).toBe('NIFTY');
    expect(symbolRoot('CRUDEOIL26DECFUT')).toBe('CRUDEOIL');
    expect(symbolRoot('GOLDM26DEC152000PE')).toBe('GOLDM');
  });
  it('non-derivatives: strip trailing digits, never empty', () => {
    expect(symbolRoot('RELIANCE')).toBe('RELIANCE');
    expect(symbolRoot('M&M')).toBe('M&M');
    expect(symbolRoot('BAJAJ-AUTO')).toBe('BAJAJ-AUTO');
    expect(symbolRoot('3MINDIA')).toBe('3MINDIA');
    expect(symbolRoot('')).toBe('');
  });
  it('derivativeRoot is null for equities', () => {
    expect(derivativeRoot('RELIANCE')).toBeNull();
    expect(derivativeRoot('PRINCEPIPE')).toBeNull();
    expect(derivativeRoot('M&M26DECFUT')).toBe('M&M');
  });
});

import { optionSide } from '$lib/data/decomposeSymbol.js';
describe('optionSide', () => {
  it('names the side of a real option only', () => {
    expect(optionSide('NIFTY26DEC25000CE')).toBe('CE');
    expect(optionSide('crudeoil26dec6000pe')).toBe('PE');
    for (const s of ['RELIANCE', 'BAJFINANCE', 'NIFTY26DECFUT', '', null]) expect(optionSide(s)).toBeNull();
  });
});
