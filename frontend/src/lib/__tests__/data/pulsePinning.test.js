import { describe, it, expect } from 'vitest';
import { PIN_ORDER, PINNED_INDEX_UNDERLYINGS, pinRank, pinCategory, compareMainRows, annotateMainRowFlags } from '$lib/data/pulsePinning.js';

describe('pulsePinning', () => {
  it('ranks known underlyings and defaults to 999', () => {
    expect(pinRank({ underlying: 'nifty' })).toBe(1);
    expect(pinRank({ underlying: 'ZZZ' })).toBe(999);
    expect(PINNED_INDEX_UNDERLYINGS.has('GOLD')).toBe(true);
    expect(PIN_ORDER.COPPER).toBe(22);
  });
  it('categorises ranks', () => {
    expect(pinCategory(3)).toBe('idx');
    expect(pinCategory(13)).toBe('fx');
    expect(pinCategory(14)).toBe('commodity');
    expect(pinCategory(999)).toBe('other');
  });
  it('sorts by major order then group order then symbol', () => {
    const a = { _majorOrder: 2, tradingsymbol: 'B', underlying: 'B', kind: 'spot' };
    const b = { _majorOrder: 1, tradingsymbol: 'A', underlying: 'A', kind: 'spot' };
    expect(compareMainRows(a, b, {})).toBeGreaterThan(0);
    const c = { _majorOrder: 1, tradingsymbol: 'C', underlying: 'C', kind: 'spot' };
    expect(compareMainRows(b, c, { C: 0, A: 1 })).toBeGreaterThan(0);
  });
  it('flags first rows of majors and mover groups', () => {
    const rows = [
      { _majorGroup: 'watchlist' }, { _majorGroup: 'watchlist' },
      { _majorGroup: 'movers', _moverDirection: 'winners', _moverGroup: 'underlying' },
      { _majorGroup: 'movers', _moverDirection: 'losers', _moverGroup: 'underlying' },
    ];
    annotateMainRowFlags(rows);
    expect(rows.map(r => r._majorFirst)).toEqual([true, false, true, false]);
    expect(rows[3]._moverDirectionFirst).toBe(true);
    expect(rows[3]._moverGroupFirst).toBe(true);
    expect(rows[0]._moverGroupFirst).toBe(false);
  });
});
