import { describe, it, expect } from 'vitest';
import { countPastSessionOpen, ordersStaleAccounts } from '$lib/data/ordersNotice.js';

const day = 24 * 3600 * 1000;
const iso = (ms) => new Date(ms).toISOString();

describe('countPastSessionOpen (#56 G8)', () => {
  it('counts working rows from a previous session only', () => {
    const rows = [
      { status: 'OPEN', created_at: iso(Date.now() - 3 * day) },
      { status: 'CANCEL_FAILED', created_at: iso(Date.now() - 2 * day) },
      { status: 'OPEN', created_at: iso(Date.now() - 60 * 1000) },
      { status: 'COMPLETE', created_at: iso(Date.now() - 3 * day) },
      { status: 'OPEN' },
    ];
    expect(countPastSessionOpen(rows)).toBe(2);
  });
  it('handles empty input', () => {
    expect(countPastSessionOpen(null)).toBe(0);
    expect(countPastSessionOpen([])).toBe(0);
  });
  it('exposes the stale-accounts store, empty by default', () => {
    let v; ordersStaleAccounts.subscribe((x) => { v = x; })();
    expect(v).toEqual([]);
  });
});

import { ALGO_FEED_LIMIT, algoFeedCapOf, algoFeedCapped } from '$lib/data/ordersNotice.js';

describe('algo feed cap (#56)', () => {
  it('requests more than the old 100-row cap', () => {
    expect(ALGO_FEED_LIMIT).toBeGreaterThan(100);
    expect(ALGO_FEED_LIMIT).toBeLessThanOrEqual(500);
  });
  it('reports the cap only when the feed came back full', () => {
    expect(algoFeedCapOf(new Array(ALGO_FEED_LIMIT).fill({}))).toBe(ALGO_FEED_LIMIT);
    expect(algoFeedCapOf(new Array(ALGO_FEED_LIMIT - 1).fill({}))).toBe(0);
    expect(algoFeedCapOf(null)).toBe(0);
  });
  it('the cap store starts at 0', () => {
    let v; algoFeedCapped.subscribe((x) => { v = x; })();
    expect(v).toBe(0);
  });
});
