import { describe, it, expect, beforeEach } from 'vitest';
import { readStateCacheEntry, writeStateCacheEntry } from '$lib/data/derivativesStateCache.js';

const KEY = 'test:deriv-state';
const SKEY = 'rbq.cache.' + KEY;
const TTL = 5 * 60 * 1000;

function mockStorage() {
  const m = new Map();
  return {
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => { m.set(k, String(v)); },
    removeItem: (k) => { m.delete(k); },
    clear: () => m.clear(),
    key: (i) => [...m.keys()][i] ?? null,
    get length() { return m.size; },
  };
}

beforeEach(() => {
  globalThis.sessionStorage = /** @type {any} */ (mockStorage());
  globalThis.localStorage = /** @type {any} */ (mockStorage());
});

describe('derivativesStateCache', () => {
  it('returns null when nothing is stored', () => {
    expect(readStateCacheEntry(KEY, SKEY, TTL)).toBeNull();
  });
  it('round-trips a fresh payload through the session tier', () => {
    writeStateCacheEntry(KEY, SKEY, TTL, { ts: Date.now(), selectedUnderlying: 'NIFTY' });
    const d = readStateCacheEntry(KEY, SKEY, TTL);
    expect(d.selectedUnderlying).toBe('NIFTY');
    expect(d._stale).toBe(false);
  });
  it('marks an expired session entry stale (SWR) instead of dropping it', () => {
    sessionStorage.setItem(SKEY, JSON.stringify({ ts: Date.now() - TTL - 1000, selectedUnderlying: 'GOLD' }));
    const d = readStateCacheEntry(KEY, SKEY, TTL);
    expect(d?.selectedUnderlying).toBe('GOLD');
    expect(d._stale).toBe(true);
  });
  it('survives malformed session JSON', () => {
    sessionStorage.setItem(SKEY, '{not json');
    expect(() => readStateCacheEntry(KEY, SKEY, TTL)).not.toThrow();
  });
  it('write never throws when storage throws', () => {
    globalThis.sessionStorage = /** @type {any} */ ({ setItem() { throw new Error('quota'); }, getItem() { return null; }, removeItem() {} });
    expect(() => writeStateCacheEntry(KEY, SKEY, TTL, { ts: 1 })).not.toThrow();
  });
});
