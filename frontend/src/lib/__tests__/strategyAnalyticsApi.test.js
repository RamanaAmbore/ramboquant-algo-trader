/**
 * strategyAnalyticsApi.test.js — fetchStrategyAnalytics() must forward each
 * leg's `fallback_ltp` (built by buildCleanLegs from the positions row) to
 * POST /api/options/strategy-analytics. The first cut of the fallback fix
 * set it in buildCleanLegs but this mapper re-picked fields and silently
 * dropped it, so the backend still fell back to avg_cost (2026-12-20).
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

vi.mock('$lib/stores', () => ({
  authStore: { getToken: vi.fn(() => null), logout: vi.fn() },
}));

import { fetchStrategyAnalytics } from '$lib/api';

describe('fetchStrategyAnalytics — fallback_ltp passthrough', () => {
  /** @type {any} */
  let fetchMock;
  beforeEach(() => {
    fetchMock = vi.fn(async () => ({
      ok: true, status: 200, statusText: 'OK',
      json: async () => ({}), headers: { get: () => null },
    }));
    globalThis.fetch = fetchMock;
  });
  afterEach(() => { vi.restoreAllMocks(); });

  const body = () => JSON.parse(fetchMock.mock.calls[0][1].body);

  it('posts to /options/strategy-analytics and forwards a numeric fallback_ltp', async () => {
    await fetchStrategyAnalytics([
      { symbol: 'goldm26dec140000ce', qty: -40, avg_cost: 314.5, ltp: null, fallback_ltp: 40.5, expiry: '2026-12-29' },
    ]);
    expect(String(fetchMock.mock.calls[0][0])).toContain('/options/strategy-analytics');
    const [leg] = body().legs;
    expect(leg.symbol).toBe('GOLDM26DEC140000CE');
    expect(leg.ltp).toBeNull();
    expect(leg.fallback_ltp).toBe(40.5);
  });

  it.each([[null], [undefined], ['']])('sends fallback_ltp=null when the leg has %p', async (v) => {
    await fetchStrategyAnalytics([{ symbol: 'X', qty: 1, fallback_ltp: v }]);
    expect(body().legs[0].fallback_ltp).toBeNull();
  });
});
