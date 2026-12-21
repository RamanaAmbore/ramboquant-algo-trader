/**
 * Slow-API resilience (2026-12-21): backoff schedule, in-flight dedupe, tick
 * guard, perf ring, and the dataStore behaviour built on them
 * (last-good retention on timeout, no failure cached as an empty book).
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

globalThis.$state = (v) => v;

const R = await import('$lib/data/requestResilience.js');
const { createDataStore } = await import('$lib/data/dataStore.svelte.js');
const { TTL } = await import('$lib/data/persistentCache.js');

describe('backoffDelayMs', () => {
  it('is 0 with no failures and doubles from 2s', () => {
    const mid = () => 0.5; // jitter factor 1.0
    expect(R.backoffDelayMs(0, mid)).toBe(0);
    expect(R.backoffDelayMs(1, mid)).toBe(2000);
    expect(R.backoffDelayMs(2, mid)).toBe(4000);
    expect(R.backoffDelayMs(3, mid)).toBe(8000);
    expect(R.backoffDelayMs(4, mid)).toBe(16000);
  });
  it('caps at 30s even with max jitter', () => {
    expect(R.backoffDelayMs(10, () => 0.999)).toBeLessThanOrEqual(30000);
    expect(R.backoffDelayMs(50, () => 0.999)).toBe(30000);
  });
  it('jitter stays within +/-20%', () => {
    expect(R.backoffDelayMs(2, () => 0)).toBe(3200);
    expect(R.backoffDelayMs(2, () => 0.9999)).toBeLessThanOrEqual(4800);
  });
});

describe('createBackoff', () => {
  it('blocks after a failure, resets on success', () => {
    const b = R.createBackoff(() => 0.5);
    expect(b.blocked(1000)).toBe(false);
    b.failure(1000);
    expect(b.blocked(1500)).toBe(true);
    expect(b.blocked(3001)).toBe(false);
    b.failure(3001);
    expect(b.fails).toBe(2);
    expect(b.blocked(3001 + 3999)).toBe(true);
    b.success();
    expect(b.fails).toBe(0);
    expect(b.blocked(3002)).toBe(false);
  });
});

describe('createInflight', () => {
  it('shares one pending promise per key and drops it once settled', async () => {
    const inf = R.createInflight();
    let n = 0;
    /** @type {any} */ let res;
    const factory = () => { n++; return new Promise((r) => { res = r; }); };
    const a = inf.run('/p', factory);
    const b = inf.run('/p', factory);
    expect(a).toBe(b);
    expect(n).toBe(1);
    expect(inf.has('/p')).toBe(true);
    res(1);
    await a;
    await Promise.resolve();
    expect(inf.has('/p')).toBe(false);
    inf.run('/p', () => Promise.resolve(2));
    expect(inf.size).toBe(1);
  });
});

describe('guardTick', () => {
  it('skips ticks while the previous promise is pending', async () => {
    /** @type {any} */ let res; let calls = 0;
    const g = R.guardTick(() => { calls++; return new Promise((r) => { res = r; }); });
    g(); g(); g();
    expect(calls).toBe(1);
    res(); await Promise.resolve(); await Promise.resolve();
    g();
    expect(calls).toBe(2);
  });
  it('never holds a synchronous callback', () => {
    let calls = 0;
    const g = R.guardTick(() => { calls++; });
    g(); g();
    expect(calls).toBe(2);
  });
  it('releases after a rejected promise', async () => {
    let calls = 0;
    const g = R.guardTick(() => { calls++; return Promise.reject(new Error('x')); });
    g();
    await new Promise((r) => setTimeout(r, 0));
    g();
    expect(calls).toBe(2);
  });
});

describe('perf ring + line', () => {
  it('keeps only the last N entries', () => {
    const ring = R.createPerfRing(200);
    for (let i = 0; i < 250; i++) ring.push({ ep: '/x', method: 'GET', ms: i, status: 200, aborted: false, attempt: 1, at: i });
    expect(ring.size).toBe(200);
    expect(ring.list()[0].ms).toBe(50);
    expect(ring.list().at(-1).ms).toBe(249);
  });
  it('logs only slow or aborted requests, concisely', () => {
    expect(R.perfLine({ ep: '/api/positions', method: 'GET', ms: 900, aborted: false })).toBeNull();
    expect(R.perfLine({ ep: '/api/positions', method: 'GET', ms: 12400, aborted: true }))
      .toBe('[perf] slow GET /api/positions 12.4s (aborted)');
    expect(R.perfLine({ ep: '/api/funds', method: 'GET', ms: 3500, aborted: false }))
      .toBe('[perf] slow GET /api/funds 3.5s');
  });
});

describe('isNoAnswer', () => {
  it('null/undefined are no answer; an empty book object is an answer', () => {
    expect(R.isNoAnswer(null)).toBe(true);
    expect(R.isNoAnswer(undefined)).toBe(true);
    expect(R.isNoAnswer({ rows: [] })).toBe(false);
  });
});

describe('createDataStore — last-good retention + backoff', () => {
  let n = 0;
  const key = () => `test.resilience.${++n}`;
  beforeEach(() => { vi.useFakeTimers(); vi.setSystemTime(new Date('2026-12-21T05:00:00Z')); localStorage.clear(); });
  afterEach(() => { vi.useRealTimers(); });

  const mk = (fetcher) => createDataStore({ key: key(), fetcher, ttl: TTL.minute, parse: (r) => r?.rows ?? [] });

  it('a swallowed timeout (null) keeps last-good rows, flags failure, never an empty book', async () => {
    const f = vi.fn().mockResolvedValueOnce({ rows: [{ s: 'A' }] }).mockResolvedValueOnce(null);
    const store = mk(f);
    await store.load();
    expect(store.value).toEqual([{ s: 'A' }]);
    vi.advanceTimersByTime(60_000);
    await store.load();
    expect(store.value).toEqual([{ s: 'A' }]);
    expect(store.meta.fetchFailed).toBe(true);
    expect(store.meta.degraded).toBe(true);
    expect(store.error).toBeTruthy();
  });

  it('a genuine empty book (rows: []) with no failure IS accepted as empty', async () => {
    const f = vi.fn().mockResolvedValueOnce({ rows: [{ s: 'A' }] }).mockResolvedValueOnce({ rows: [] });
    const store = mk(f);
    await store.load();
    await store.load();
    expect(store.value).toEqual([]);
    expect(store.meta.fetchFailed).toBe(false);
  });

  it('a failed first load never caches an empty answer in Tier 2', async () => {
    const k = key();
    const store = createDataStore({ key: k, fetcher: vi.fn().mockResolvedValue(null), ttl: TTL.minute, parse: (r) => r?.rows ?? [] });
    await store.load();
    expect(store.value).toBeNull();
    expect(localStorage.getItem('rbq.cache.' + k)).toBeNull();
  });

  it('skips polls while backing off; force bypasses; success resets', async () => {
    const f = vi.fn()
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValue({ rows: [{ s: 'B' }] });
    const store = mk(f);
    await store.load();                 // fails -> backoff armed
    expect(f).toHaveBeenCalledTimes(1);
    await store.load();                 // inside the window -> skipped
    expect(f).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(30_001);
    await store.load();                 // window over -> fetches, succeeds
    expect(f).toHaveBeenCalledTimes(2);
    expect(store.value).toEqual([{ s: 'B' }]);
    await store.load();                 // reset: no backoff
    expect(f).toHaveBeenCalledTimes(3);
  });

  it('force:true always goes through even during backoff', async () => {
    const f = vi.fn().mockRejectedValueOnce(new Error('x')).mockResolvedValue({ rows: [] });
    const store = mk(f);
    await store.load();
    await store.load({ force: true });
    expect(f).toHaveBeenCalledTimes(2);
  });

  it('concurrent loads while a slow request is pending share it (1 in flight)', async () => {
    /** @type {any} */ let res;
    const f = vi.fn(() => new Promise((r) => { res = r; }));
    const store = mk(f);
    const a = store.load(); const b = store.load(); const c = store.load();
    expect(f).toHaveBeenCalledTimes(1);
    res({ rows: [] });
    await Promise.all([a, b, c]);
  });
});
