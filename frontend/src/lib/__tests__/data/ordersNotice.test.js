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
