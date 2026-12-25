import { fetchOrderEvents, fetchActiveChases } from '$lib/api';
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

/** Per-symbol pending qty from the open order rows (quantity - filled_quantity).
 *  The events feed carries only {order_id, kind, message}, so the quantities
 *  come from /orders/chases/active (the rows the backend serves with them). */
export function pendingQtyBySymbol(rows) {
  /** @type {Record<string,number>} */
  const map = {};
  for (const r of rows || []) {
    if (String(r.status || 'OPEN').toUpperCase() !== 'OPEN') continue;
    const sym = r.symbol ?? r.tradingsymbol;
    if (!sym) continue;
    const qty = Number(r.quantity || 0) - Number(r.filled_quantity || 0);
    if (qty > 0) map[sym] = (map[sym] || 0) + qty;
  }
  return map;
}

async function _fetchOpenOrders() {
  try {
    const [res, active] = await Promise.all([
      fetchOrderEvents(OPEN_ORDERS_FEED_LIMIT, 'open'),
      fetchActiveChases().catch(() => null),
    ]);
    const raw = Array.isArray(res) ? res : (res?.events ?? res?.orders ?? []);
    if (Array.isArray(active)) openOrderQtyBySymbol.set(pendingQtyBySymbol(active));
    return raw;
  } catch (_) { /* keep stale on error */
    return null;
  }
}
