import { fetchOrderEvents } from '$lib/api';
import { writable } from 'svelte/store';

/** symbol → total pending qty across all OPEN orders */
export const openOrderQtyBySymbol = writable(/** @type {Record<string,number>} */ ({}));

/** Widest limit any open-orders consumer needs. The layout's chase cadence
 *  (fast while an order is open) and the derivatives qty map both read the
 *  SAME feed, so the feed is requested once at this limit, never once per
 *  consumer at different limits. */
export const OPEN_ORDERS_FEED_LIMIT = 200;

/** @type {Promise<any[] | null> | null} */
let _inflight = null;

/**
 * Fetch the shared open-orders feed once and publish the qty map. Concurrent
 * callers share one in-flight request. Resolves to the raw event rows, or
 * `null` on error (callers keep their previous state).
 * @returns {Promise<any[] | null>}
 */
export function pollOpenOrders() {
  if (_inflight) return _inflight;
  _inflight = _fetchOpenOrders().finally(() => { _inflight = null; });
  return _inflight;
}

async function _fetchOpenOrders() {
  try {
    const res = await fetchOrderEvents(OPEN_ORDERS_FEED_LIMIT, 'open');
    const raw = Array.isArray(res) ? res : (res?.events ?? res?.orders ?? []);
    /** @type {Record<string,number>} */
    const map = {};
    for (const ev of raw) {
      const sym = ev.symbol ?? ev.tradingsymbol;
      if (!sym) continue;
      const qty = Number(ev.quantity || 0);
      if (qty > 0) map[sym] = (map[sym] || 0) + qty;
    }
    openOrderQtyBySymbol.set(map);
    return raw;
  } catch (_) { /* keep stale on error */
    return null;
  }
}
