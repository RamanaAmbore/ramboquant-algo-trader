import { describe, it, expect } from 'vitest';
import { hasMaskedAccount, purgeMaskedCache } from '$lib/data/maskedCachePurge.js';

function fakeStorage(entries) {
  const m = new Map(Object.entries(entries));
  return {
    get length() { return m.size; },
    key: (i) => [...m.keys()][i] ?? null,
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    removeItem: (k) => { m.delete(k); },
    _keys: () => [...m.keys()],
  };
}

describe('maskedCachePurge', () => {
  it('detects masked account codes only', () => {
    expect(hasMaskedAccount('{"account":"Z1####"}')).toBe(true);
    expect(hasMaskedAccount('{"account":"ZG####"}')).toBe(true);
    expect(hasMaskedAccount('{"account":"ZG0790"}')).toBe(false);
    expect(hasMaskedAccount('{"title":"## heading ####"}')).toBe(false);
    expect(hasMaskedAccount(null)).toBe(false);
  });
  it('removes only masked rbq.cache entries', () => {
    const s = fakeStorage({
      'rbq.cache.positions': '{"rows":[{"account":"D1####"}]}',
      'rbq.cache.holdings': '{"rows":[{"account":"DH3747"}]}',
      'other.key': '{"account":"D1####"}',
    });
    expect(purgeMaskedCache(/** @type {any} */ (s))).toEqual(['rbq.cache.positions']);
    expect(s._keys().sort()).toEqual(['other.key', 'rbq.cache.holdings']);
  });
});
