import { describe, it, expect } from 'vitest';
import { pickAnchorExchange, anchorQuoteKey } from '$lib/data/anchorQuoteKey.js';

describe('anchorQuoteKey', () => {
  it('prefers MCX over NCO regardless of feed order', () => {
    expect(pickAnchorExchange(['NCO', 'MCX'])).toBe('MCX');
    expect(pickAnchorExchange(['MCX', 'NCO'])).toBe('MCX');
  });
  it('uses the anchor own exchange, never a borrowed front-month one', () => {
    expect(anchorQuoteKey('GOLD27FEBFUT', ['MCX', 'NCO'], 'NCO')).toBe('MCX:GOLD27FEBFUT');
  });
  it('falls back when the instruments cache has no entry', () => {
    expect(anchorQuoteKey('X', [], 'MCX')).toBe('MCX:X');
    expect(anchorQuoteKey('X', null, 'NFO')).toBe('NFO:X');
  });
  it('single-exchange symbol keeps its exchange', () => {
    expect(anchorQuoteKey('NIFTY26DECFUT', ['NFO'])).toBe('NFO:NIFTY26DECFUT');
  });
});
