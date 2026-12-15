import { describe, it, expect } from 'vitest';
import { anchorQuoteKey } from '$lib/data/anchorQuoteKey.js';

describe('anchorQuoteKey — GOLD/GOLDM anchors never keyed NCO', () => {
  for (const sym of ['GOLD27FEBFUT', 'GOLDM27FEBFUT']) {
    it(`${sym}: MCX wins over NCO in either order`, () => {
      expect(anchorQuoteKey(sym, ['NCO', 'MCX'], 'MCX')).toBe(`MCX:${sym}`);
      expect(anchorQuoteKey(sym, ['MCX', 'NCO'], 'MCX')).toBe(`MCX:${sym}`);
    });
    it(`${sym}: cold cache falls back to MCX`, () => {
      expect(anchorQuoteKey(sym, [], 'MCX')).toBe(`MCX:${sym}`);
    });
  }
});
