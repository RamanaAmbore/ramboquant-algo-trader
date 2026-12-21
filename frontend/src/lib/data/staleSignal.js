/**
 * staleSignal.js - the ONE source for the shared `S@HH:MM` stale badge
 * (StaleBadge.svelte). Collects reasons from EXISTING signals only:
 *
 *   - data stores (marketDataStores.svelte.js): meta.fetchFailed / meta.degraded /
 *     meta.hydratedStale / store.error, with store.lastFetch as the last-good time
 *   - tick silence while a segment is open (tickStaleness.svelte.js)
 *   - per-page extras pushed through `setStaleExtras` (derivatives strategy
 *     last-known-good / cached restore, spot served 'cached', stale spot tick)
 *
 * Invariant: nothing is shown while every market is closed. A frozen closed-hours
 * snapshot, an expired-TTL cache hydration and a quiet tick stream are the
 * expected state then, not a defect. The time shown is the OLDEST real capture
 * time among the stale reasons (never a serve / now time); null when unknown.
 */
import { writable } from 'svelte/store';
import { positionsStore, pulsePositionsStore, pulseHoldingsStore, holdingsStore, fundsStore, ordersStore } from './marketDataStores.svelte.js';
import { tickStaleness } from './tickStaleness.svelte.js';
import { isNseOpen, isMcxOpen } from '../marketHours.js';

/** @typedef {{ key: string, label: string, since: number|null, note: string }} StaleReason */

/** Store-backed feeds: key -> [label, store]. */
const FEEDS = /** @type {Record<string, [string, any]>} */ ({
  positions:      ['Positions', positionsStore],
  pulsePositions: ['Positions', pulsePositionsStore],
  pulseHoldings:  ['Holdings', pulseHoldingsStore],
  holdings:       ['Holdings', holdingsStore],
  funds:          ['Funds', fundsStore],
  orders:         ['Orders', ordersStore],
});

/** Which reason keys feed each scope. `ticks`, `strategy`, `spot` come from the tick watchdog / page extras. */
export const STALE_SCOPES = /** @type {Record<string, string[]>} */ ({
  portfolio:   ['positions', 'holdings', 'funds', 'ticks'],
  pulse:       ['pulsePositions', 'pulseHoldings', 'ticks'],
  derivatives: ['positions', 'holdings', 'strategy', 'spot', 'ticks'],
  orders:      ['orders', 'ticks'],
  // Card-level scopes (CardHeader `staleScope`): only the feeds that card renders.
  payoff:         ['strategy', 'spot', 'ticks'],
  book:           ['positions'],
  pulsePositions: ['pulsePositions', 'ticks'],
  pulseHoldings:  ['pulseHoldings'],
  orderbook:      ['orders'],
});

/** Page scope for a route; every other algo page is covered by the NavStrip feeds ('portfolio'). */
export function scopeForPath(/** @type {string} */ path) {
  const p = String(path || '');
  if (p.startsWith('/pulse')) return 'pulse';
  if (p.startsWith('/admin/derivatives')) return 'derivatives';
  if (p.startsWith('/orders')) return 'orders';
  return 'portfolio';
}

/** Page-pushed reasons, keyed by owner so a page can replace / clear its own set. */
export const staleExtras = writable(/** @type {Record<string, StaleReason[]>} */ ({}));
export function setStaleExtras(/** @type {string} */ owner, /** @type {StaleReason[]} */ reasons) {
  staleExtras.update((m) => ({ ...m, [owner]: reasons }));
}
export function clearStaleExtras(/** @type {string} */ owner) {
  staleExtras.update((m) => { const n = { ...m }; delete n[owner]; return n; });
}

/** IST HH:MM of an epoch-ms time; '--:--' when unknown. */
export function fmtStaleTime(/** @type {number|null|undefined} */ ts) {
  if (typeof ts !== 'number' || !Number.isFinite(ts) || ts <= 0) return '--:--';
  try {
    return new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' }).format(ts);
  } catch (_) { return '--:--'; }
}

/** Reason for one data store, from its existing meta flags; null when healthy. */
export function storeReason(/** @type {string} */ key, /** @type {string} */ label, /** @type {any} */ store) {
  if (!store) return null;
  const m = store.meta || {};
  const lastGood = store.lastFetch > 0 ? store.lastFetch : null;
  if (m.fetchFailed || (store.error && store.value != null)) return { key, label, since: lastGood, note: 'retrying' };
  if (m.degraded) return { key, label, since: lastGood, note: 'degraded feed' };
  if (m.hydratedStale) return { key, label, since: lastGood, note: 'cached copy, refreshing' };
  return null;
}

/**
 * Pure collector: reasons -> badge view. `marketOpen=false` yields null (frozen-snapshot rule).
 * @param {StaleReason[]} reasons @param {boolean} marketOpen
 * @returns {{ label: string, lines: string[], since: number|null, keys: string } | null}
 */
export function buildStaleView(reasons, marketOpen) {
  if (!marketOpen || !reasons.length) return null;
  const times = reasons.map((r) => r.since).filter((t) => typeof t === 'number' && t > 0);
  const since = times.length ? Math.min(.../** @type {number[]} */ (times)) : null;
  return {
    label: `S@${fmtStaleTime(since)}`,
    since,
    keys: [...new Set(reasons.map((r) => r.key))].join(' '),
    lines: reasons.map((r) => `${r.label}: last good ${fmtStaleTime(r.since)} · ${r.note}`),
  };
}

/**
 * Read the live reasons for a scope. Call inside $derived / $effect so the store
 * getters are tracked; pass the current value of `staleExtras`.
 * @param {string} scope @param {Record<string, StaleReason[]>} [extras]
 * @returns {StaleReason[]}
 */
export function staleReasons(scope, extras = {}) {
  const keys = STALE_SCOPES[scope] || STALE_SCOPES.portfolio;
  /** @type {StaleReason[]} */
  const out = [];
  for (const k of keys) {
    const f = FEEDS[k];
    if (f) { const r = storeReason(k, f[0], f[1]); if (r) out.push(r); }
  }
  if (keys.includes('ticks') && tickStaleness.stale) {
    out.push({ key: 'ticks', label: 'Live ticks', since: tickStaleness.sinceMs || null, note: 'no updates' });
  }
  for (const list of Object.values(extras)) {
    for (const r of list) if (keys.includes(r.key)) out.push(r);
  }
  return out;
}

/** True while any trading segment is open (the gate for showing anything). */
export function anyMarketOpen() { return isNseOpen() || isMcxOpen(); }
