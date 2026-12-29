/**
 * apiColdLoadDedupe.test.js — cold-load request de-duplication in api.js
 * (#59): book GETs, /orders/chases/active and /quote/batch are each issued
 * once per burst, even when the first response settles before the second
 * caller asks. Perf-budget guard behind chart_1y_and_overlay.spec.js.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

vi.mock('$lib/stores', () => ({
  authStore: { getToken: vi.fn(() => null), logout: vi.fn() },
}));

import { fetchPositions, fetchActiveChases, batchQuote, dropBookReuse } from '$lib/api';

const ok = (body) => ({
  ok: true, status: 200, statusText: 'OK', json: async () => body, headers: { get: () => null },
});
let fetchSpy;
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] });
  fetchSpy = vi.fn(async () => ok({ rows: [1] }));
  globalThis.fetch = /** @type {any} */ (fetchSpy);
});
afterEach(() => { vi.useRealTimers(); delete globalThis.fetch; });

describe('cold-load de-duplication', () => {
  it('reuses a just-settled positions book, clones per caller, refetches later or when fresh', async () => {
    const a = await fetchPositions();
    const b = await fetchPositions();
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(b).toEqual(a);
    expect(b).not.toBe(a);
    await fetchPositions({ fresh: true });
    expect(fetchSpy).toHaveBeenCalledTimes(2);
    vi.setSystemTime(Date.now() + 2000);
    await fetchPositions();
    expect(fetchSpy).toHaveBeenCalledTimes(3);
  });

  it('dropBookReuse() makes the next book fetch a new request, also over an older in-flight one', async () => {
    dropBookReuse(); // clear what earlier tests settled
    await fetchPositions();
    dropBookReuse();
    const old = fetchPositions();
    expect(fetchSpy).toHaveBeenCalledTimes(2);
    dropBookReuse();
    const next = fetchPositions();
    expect(fetchSpy).toHaveBeenCalledTimes(3);
    await Promise.all([old, next]);
  });

  it('shares one in-flight chases request', async () => {
    const [a, b] = await Promise.all([fetchActiveChases(), fetchActiveChases()]);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(a).toEqual(b);
  });

  it('reuses a just-settled quote batch for the same keys only', async () => {
    await batchQuote(['NSE:NIFTY 50']);
    await batchQuote(['NSE:NIFTY 50']);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    await batchQuote(['NSE:NIFTY BANK']);
    expect(fetchSpy).toHaveBeenCalledTimes(2);
  });
});
