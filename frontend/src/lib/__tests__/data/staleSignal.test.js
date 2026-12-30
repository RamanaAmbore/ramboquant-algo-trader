import { describe, it, expect, vi } from 'vitest';

// The real stores / watchdog use runes at module scope (not importable in this harness).
const mocks = vi.hoisted(() => ({ ticks: { stale: false, sinceMs: 0 } }));
vi.mock('../../data/marketDataStores.svelte.js', () => {
  const m = () => ({ meta: {}, lastFetch: 0, error: null, value: {} });
  return { positionsStore: m(), pulsePositionsStore: m(), pulseHoldingsStore: m(), holdingsStore: m(), fundsStore: m(), ordersStore: m() };
});
vi.mock('../../data/tickStaleness.svelte.js', () => ({ tickStaleness: mocks.ticks }));
vi.mock('$lib/marketHours.js', () => ({ isNseOpen: () => true, isMcxOpen: () => false }));
import {
  buildStaleView, storeReason, fmtStaleTime, scopeForPath, STALE_SCOPES, staleReasons,
  setStaleExtras, clearStaleExtras, staleExtras,
} from '$lib/data/staleSignal.js';
import { derivStaleReasons } from '$lib/derivatives/staleReasons.js';
import { get } from 'svelte/store';
import * as feedsMod from '../../data/marketDataStores.svelte.js';
const feeds = /** @type {any} */ (feedsMod);

const T = (iso) => Date.parse(iso);
const store = (over = {}) => ({ meta: {}, lastFetch: 0, error: null, value: {}, ...over });

describe('fmtStaleTime', () => {
  it('formats IST HH:MM and --:-- when unknown', () => {
    expect(fmtStaleTime(T('2026-12-22T15:58:00Z'))).toBe('21:28');
    expect(fmtStaleTime(null)).toBe('--:--');
    expect(fmtStaleTime(0)).toBe('--:--');
    expect(fmtStaleTime(NaN)).toBe('--:--');
  });
});

describe('storeReason (existing dataStore flags only)', () => {
  it('null for a healthy store', () => { expect(storeReason('positions', 'Positions', store())).toBeNull(); });
  it('fetchFailed -> retrying, with lastFetch as the last-good time', () => {
    const r = storeReason('positions', 'Positions', store({ meta: { fetchFailed: true, degraded: true }, lastFetch: 1000 }));
    expect(r).toEqual({ key: 'positions', label: 'Positions', since: 1000, note: 'retrying' });
  });
  it('degraded / hydratedStale have their own notes', () => {
    expect(storeReason('funds', 'Funds', store({ meta: { degraded: true } })).note).toBe('degraded feed');
    expect(storeReason('funds', 'Funds', store({ meta: { hydratedStale: true }, lastFetch: 5 })).note).toBe('cached copy, refreshing');
  });
  it('unknown last-good time stays null (never now)', () => {
    expect(storeReason('funds', 'Funds', store({ meta: { degraded: true } })).since).toBeNull();
  });
  it('store.error with a value counts; error with no value does not', () => {
    expect(storeReason('orders', 'Orders', store({ error: 'x' }))).not.toBeNull();
    expect(storeReason('orders', 'Orders', store({ error: 'x', value: null }))).toBeNull();
  });
});

describe('buildStaleView', () => {
  const a = { key: 'positions', label: 'Positions', since: T('2026-12-22T15:58:00Z'), note: 'retrying' };
  const b = { key: 'ticks', label: 'Live ticks', since: T('2026-12-22T16:10:00Z'), note: 'no updates' };
  it('null while the market is closed (frozen-snapshot rule) or with no reasons', () => {
    expect(buildStaleView([a], false)).toBeNull();
    expect(buildStaleView([], true)).toBeNull();
  });
  it('label uses the OLDEST capture time and the popup lists every item', () => {
    const v = buildStaleView([b, a], true);
    expect(v.label).toBe('S@21:28');
    expect(v.lines).toEqual(['Live ticks: last good 21:40 · no updates', 'Positions: last good 21:28 · retrying']);
    expect(v.keys).toBe('ticks positions');
  });
  it('S@--:-- when no reason has a real time', () => {
    expect(buildStaleView([{ ...a, since: null }], true).label).toBe('S@--:--');
  });
});

describe('scopes', () => {
  it('route -> scope, default portfolio', () => {
    expect(scopeForPath('/pulse')).toBe('pulse');
    expect(scopeForPath('/admin/derivatives')).toBe('derivatives');
    expect(scopeForPath('/orders')).toBe('orders');
    expect(scopeForPath('/dashboard')).toBe('portfolio');
    expect(scopeForPath('')).toBe('portfolio');
  });
  it('every scope key list is non-empty', () => {
    for (const k of Object.values(STALE_SCOPES)) expect(k.length).toBeGreaterThan(0);
  });
  it('only page-level scopes exist: the badge lives in the page header, never in a card header', () => {
    expect(Object.keys(STALE_SCOPES).sort()).toEqual(['derivatives', 'orders', 'portfolio', 'pulse']);
  });
});

describe('page extras', () => {
  it('only extras whose key is in the scope are collected; clear removes them', () => {
    setStaleExtras('t', [{ key: 'strategy', label: 'Strategy', since: 1, note: 'retrying' }]);
    expect(staleReasons('derivatives', get(staleExtras)).some((r) => r.key === 'strategy')).toBe(true);
    expect(staleReasons('orders', get(staleExtras)).some((r) => r.key === 'strategy')).toBe(false);
    clearStaleExtras('t');
    expect(staleReasons('derivatives', get(staleExtras)).some((r) => r.key === 'strategy')).toBe(false);
  });
});

describe('staleReasons reads the existing store flags and tick watchdog', () => {
  it('a failed positions store and stale ticks surface per scope', () => {
    expect(staleReasons('portfolio')).toEqual([]);
    feeds.positionsStore.meta = { fetchFailed: true, degraded: true };
    feeds.positionsStore.lastFetch = 1234;
    mocks.ticks.stale = true; mocks.ticks.sinceMs = 999;
    const p = staleReasons('portfolio');
    expect(p.map((r) => r.key)).toEqual(['positions', 'ticks']);
    expect(p[1].since).toBe(999);
    // pulse reads the one book, so a failed positions store surfaces there too
    expect(staleReasons('pulse').map((r) => r.key)).toEqual(['positions', 'ticks']);
    feeds.positionsStore.meta = {}; mocks.ticks.stale = false;
    expect(staleReasons('portfolio')).toEqual([]);
  });
});

describe('derivStaleReasons', () => {
  const base = { stratFails: 0, goodAt: null, hydratedStale: false, strategy: null, spotTickStale: false, spotTickTs: null };
  it('healthy -> none', () => { expect(derivStaleReasons(base)).toEqual([]); });
  it('failed refetch uses the last GOOD time; cached restore likewise', () => {
    expect(derivStaleReasons({ ...base, stratFails: 2, goodAt: 99 })[0]).toMatchObject({ key: 'strategy', since: 99, note: 'retrying' });
    expect(derivStaleReasons({ ...base, hydratedStale: true, goodAt: 7 })[0]).toMatchObject({ key: 'strategy', since: 7 });
  });
  it('backend cached spot / leg quote and a frozen spot tick', () => {
    expect(derivStaleReasons({ ...base, strategy: { spot_source: 'cached' } })[0]).toMatchObject({ key: 'spot', since: null });
    expect(derivStaleReasons({ ...base, strategy: { legs: [{ ltp_source: 'cached' }] } })).toHaveLength(1);
    expect(derivStaleReasons({ ...base, spotTickStale: true, spotTickTs: 55 })[0]).toMatchObject({ key: 'spot', since: 55 });
  });
});

describe('pulse scope reads the one book (#187)', () => {
  it('names the positions and holdings feeds, not removed pulse copies', () => {
    expect(STALE_SCOPES.pulse).toEqual(['positions', 'holdings', 'ticks']);
  });
});
