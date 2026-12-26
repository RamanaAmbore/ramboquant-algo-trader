import { writable } from 'svelte/store';
import { isCurrentTradingSession, parseBrokerTs } from '$lib/dateFormat.js';

/** Masked accounts whose broker order fetch failed on the last poll; their rows
 *  are the last snapshot, not live (#56 G17). */
export const ordersStaleAccounts = writable(/** @type {string[]} */ ([]));

/** Rows requested from the algo order feed (backend caps at 500). When the feed
 *  returns that many, older rows exist that are not listed (#56). */
export const ALGO_FEED_LIMIT = 300;
/** ALGO_FEED_LIMIT when the last algo feed came back full, else 0. */
export const algoFeedCapped = writable(0);

/** @param {any[]} rows @returns {number} */
export const algoFeedCapOf = (rows) => ((rows || []).length >= ALGO_FEED_LIMIT ? ALGO_FEED_LIMIT : 0);

const OPEN_LIKE = new Set(['OPEN', 'TRIGGER PENDING', 'TRIGGER_PENDING', 'CANCEL_FAILED']);

/** Rows still showing a working state from a PRIOR trading session. A day order
 *  cannot still be working then; the row is unconfirmed, not live (#56 G8). */
export function countPastSessionOpen(rows) {
  let n = 0;
  for (const o of rows || []) {
    if (!OPEN_LIKE.has(String(o?.status || '').toUpperCase())) continue;
    const raw = o?.order_timestamp || o?.created_at;
    if (!raw) continue;
    const d = parseBrokerTs(String(raw).trim(), o?.order_timestamp ? undefined : { naiveAs: 'utc' });
    const ms = d ? d.getTime() : Date.parse(String(raw));
    if (Number.isFinite(ms) && !isCurrentTradingSession(ms)) n += 1;
  }
  return n;
}
