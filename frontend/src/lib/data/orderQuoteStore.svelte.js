// orderQuoteStore.svelte.js — one in-memory quote entry per EXCHANGE:SYMBOL for
// the order surfaces. Ticket depth and spread poll it; chain rows publish their
// top of book into it. One poller per key however many tickets are mounted, one
// request in flight, never persisted (symbolStore stays the LTP owner; it is
// keyed by symbol only and saved to localStorage, so depth does not live there).

import { SvelteMap } from 'svelte/reactivity';
import { DEFAULT_FO_EXCHANGE } from './exchangeDefaults.js';
import { fetchQuote } from '$lib/api';
import { orderInFlight } from '$lib/order/orderPriority.js';
import { quoteIsUsable } from '$lib/order/quoteGuard.js';

export const DEPTH_POLL_MS = 2000;
const HELD_RETRY_MS = 500;

/** @typedef {{bid: number|null, ask: number|null, ltp: number|null, at: number}} Top */

const _entries = new Map();
/** Top of book per key, reactive for the chain cells. */
const _tops = new SvelteMap();

export const quoteKey = (/** @type {string} */ exchange, /** @type {string} */ symbol) =>
  `${String(exchange || DEFAULT_FO_EXCHANGE).toUpperCase()}:${String(symbol || '').toUpperCase()}`;

function _entry(/** @type {string} */ exchange, /** @type {string} */ symbol) {
  const key = quoteKey(exchange, symbol);
  let e = _entries.get(key);
  if (!e) {
    e = { exchange, symbol, subs: new Set(), timer: null, inflight: false, full: null, fullAt: 0 };
    _entries.set(key, e);
  }
  return e;
}

function _setTop(/** @type {string} */ key, /** @type {Top} */ top) {
  const prev = _tops.get(key);
  if (!prev || prev.at <= top.at) _tops.set(key, top);
}

function _schedule(/** @type {any} */ e, /** @type {number} */ ms) {
  clearTimeout(e.timer);
  e.timer = e.subs.size ? setTimeout(() => _poll(e), ms) : null;
}

async function _poll(/** @type {any} */ e) {
  // The next poll is scheduled after this one settles: a slow quote is awaited,
  // never overlapped or thrown away.
  if (e.inflight || !e.subs.size) return;
  clearTimeout(e.timer);
  if (orderInFlight()) { _schedule(e, HELD_RETRY_MS); return; }
  e.inflight = true;
  let msg;
  try {
    const result = await fetchQuote(e.exchange, e.symbol);
    msg = { result };
    if (quoteIsUsable(result)) {
      e.full = result;
      e.fullAt = Date.now();
      _setTop(quoteKey(e.exchange, e.symbol), {
        bid: result.depth_buy?.[0]?.price ?? result.bid ?? null,
        ask: result.depth_sell?.[0]?.price ?? result.ask ?? null,
        ltp: result.ltp, at: e.fullAt,
      });
    }
  } catch (error) {
    msg = { error };
  }
  e.inflight = false;
  _schedule(e, DEPTH_POLL_MS);
  // One listener throwing must not starve the others or the poller.
  for (const fn of [...e.subs]) {
    try { fn(msg); } catch (err) { console.warn('quote listener failed', err); }
  }
}

/**
 * Poll one contract's depth while subscribed. A second subscriber shares the
 * poller and gets the last answer at once when it is younger than one cadence.
 * @param {string} exchange @param {string} symbol
 * @param {(msg: {result?: any, error?: any}) => void} listener
 * @returns {() => void} unsubscribe
 */
export function subscribeQuote(exchange, symbol, listener) {
  const e = _entry(exchange, symbol);
  e.subs.add(listener);
  if (e.full && Date.now() - e.fullAt < DEPTH_POLL_MS) listener({ result: e.full });
  if (e.subs.size === 1) _poll(e);
  return () => {
    e.subs.delete(listener);
    if (!e.subs.size) { clearTimeout(e.timer); e.timer = null; }
  };
}

/** Poll now (manual refresh); joins the request already out, if any. */
export function refreshQuote(/** @type {string} */ exchange, /** @type {string} */ symbol) {
  _poll(_entry(exchange, symbol));
}

/** Chain rows feed the same entry, keyed by the row's own exchange. A row
 *  without real depth carries the last price in bid/ask, so it is not a book. */
export function publishChainTop(/** @type {any} */ cell, /** @type {number} */ at) {
  if (!cell?.sym || cell.depthAvail !== true || !(cell.bid > 0) || !(cell.ask > 0)) return;
  _setTop(quoteKey(cell.exchange, cell.sym), { bid: cell.bid, ask: cell.ask, ltp: cell.ltp ?? null, at });
}

/** A chain cell with the newest bid/ask known for its contract. */
export function withNewestTop(/** @type {any} */ cell, /** @type {number} */ cellAt) {
  const top = cell?.sym ? _tops.get(quoteKey(cell.exchange, cell.sym)) : null;
  if (!top || top.at <= cellAt || !(Number(top.bid) > 0) || !(Number(top.ask) > 0)) return cell;
  return { ...cell, bid: top.bid, ask: top.ask, depthAvail: true };
}

/** Test helper. */
export function resetQuoteStore() {
  for (const e of _entries.values()) clearTimeout(e.timer);
  _entries.clear();
  _tops.clear();
}
