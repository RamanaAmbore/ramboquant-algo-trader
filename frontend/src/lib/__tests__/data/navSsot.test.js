import { describe, it, expect, vi, afterEach } from 'vitest';
import { navDayPct, firmDayPnlOf, dayChangePct } from '$lib/data/nav.js';
import { createNavResource, emptyNavSlice, fetchInvestorPortal } from '$lib/data/navResource.js';

afterEach(() => vi.unstubAllGlobals());

describe('NAV day % is firm Day P&L over firm NAV', () => {
  it('differs from the market-value Day %, and is null without a basis', () => {
    expect(navDayPct(50_000, 10_000_000)).toBeCloseTo(0.5);
    expect(dayChangePct(50_000, 4_000_000)).toBeCloseTo(1.25);
    expect(navDayPct(null, 10_000_000)).toBeNull();
    expect(navDayPct(50_000, 0)).toBeNull();
    expect(navDayPct(0, 10_000_000)).toBe(0);
  });
});

describe('firmDayPnlOf', () => {
  const base = { role: 'admin', nonLive: false, positions: 30, holdings: 20, server: 90 };
  it('uses the live book when both legs landed', () => expect(firmDayPnlOf(base)).toBe(50));
  it('uses the server figure for a trader (scoped book)', () =>
    expect(firmDayPnlOf({ ...base, role: 'trader' })).toBe(90));
  it('uses the server figure for a sim or paper book', () =>
    expect(firmDayPnlOf({ ...base, nonLive: true })).toBe(90));
  it('uses the server figure until both legs land, then a partial only without one', () => {
    expect(firmDayPnlOf({ ...base, holdings: null })).toBe(90);
    expect(firmDayPnlOf({ ...base, holdings: null, server: undefined })).toBe(30);
    expect(firmDayPnlOf({ ...base, positions: null, holdings: null, server: undefined })).toBeNull();
  });
});

describe('createNavResource', () => {
  const deferred = () => {
    let resolve = /** @type {any} */ (null), reject = /** @type {any} */ (null);
    const promise = new Promise((a, b) => { resolve = a; reject = b; });
    return { promise, resolve, reject };
  };

  it('concurrent loads share one fetch', async () => {
    const d = deferred();
    const fetcher = vi.fn(() => d.promise);
    const state = emptyNavSlice();
    const res = createNavResource(state, fetcher);
    const a = res.load(), b = res.load();
    d.resolve({ firm_nav: 1 });
    await Promise.all([a, b]);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(state.value).toEqual({ firm_nav: 1 });
    expect(state.loading).toBe(false);
  });

  it('keeps the last good value and reports the error', async () => {
    const fetcher = vi.fn().mockResolvedValueOnce({ n: 1 }).mockRejectedValueOnce(new Error('boom'));
    const state = emptyNavSlice();
    const res = createNavResource(state, fetcher);
    await res.load();
    await expect(res.load()).rejects.toThrow('boom');
    expect(state.value).toEqual({ n: 1 });
    expect(state.error).toBe('boom');
  });

  it('clear() drops a late answer from the previous identity', async () => {
    const d = deferred();
    const state = emptyNavSlice();
    const res = createNavResource(state, () => d.promise);
    const p = res.load();
    res.clear();
    d.resolve({ share_nav: 5 });
    await p;
    expect(state.value).toBeNull();
  });

  it('a different key never shows the previous key\'s value', async () => {
    const state = emptyNavSlice();
    const res = createNavResource(state, async (t) => ({ t }));
    await res.load('a', 'a');
    const p = res.load('b', 'b');
    expect(state.value).toBeNull();
    await p;
    expect(state.value).toEqual({ t: 'b' });
  });
});

describe('fetchInvestorPortal', () => {
  it('returns slice and history, and surfaces the server detail', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url) => ({
      ok: true,
      json: async () => (String(url).includes('history') ? { rows: [{ nav_share: 1 }] } : { nav_share: 2 }),
    })));
    expect(await fetchInvestorPortal('t')).toEqual({ slice: { nav_share: 2 }, history: [{ nav_share: 1 }] });
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, json: async () => ({ detail: 'Link revoked' }) })));
    await expect(fetchInvestorPortal('t')).rejects.toThrow('Link revoked');
  });
});
