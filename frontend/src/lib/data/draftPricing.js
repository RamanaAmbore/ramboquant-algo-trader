// Draft entry price resolver (issue #24, items 3 and 4) - pure, no runes, so
// it is unit-testable in Vitest and shared by every draft-creating surface
// (OrderTicket single leg, SymbolPanel basket/Chain legs).
//
// A draft never places a broker order, so it never needs depth, margin or an
// open market. What it needs is an entry price:
//   - market OPEN   -> the live LTP;
//   - market CLOSED -> the LAST LTP (last session's close/last traded price).
// Source order, first usable wins:
//   1. a genuinely recent WS tick (ltp_ts > 0 and not stale) - the same
//      freshness rule the ticket's price auto-fill uses (REST publishers write
//      ltp_ts 0 on purpose, so ltp_ts > 0 means "really ticked");
//   2. the ticket's own polled quote ltp (/api/quote also serves the last
//      traded price while closed);
//   3. closed market only: the store's last known ltp, however it got there
//      (REST publish, cold hydrate) - while open a never-ticked store value
//      could be weeks old, so it is not trusted;
//   4. the caller's limit / typed price (bid/ask fallback, last resort).
// Result `source` is 'live' | 'last' | 'limit' | 'none'. The label is honest:
// 'live' only when the market is open, 'last' for any LTP read while closed.

import { isTimestampStale } from './symbolStoreArbitration.js';

/** @param {unknown} v */
const pos = (v) => { const n = Number(v); return Number.isFinite(n) && n > 0 ? n : 0; };

/**
 * @param {{
 *   snap?: {ltp?: number|null, ltp_ts?: number|null} | null,
 *   quoteLtp?: number|null,
 *   limit?: number|string|null,
 *   marketOpen: boolean,
 *   now?: number,
 * }} a
 * @returns {{ price: number|null, source: 'live'|'last'|'limit'|'none' }}
 */
export function resolveDraftPrice(a) {
  const now = a.now ?? Date.now();
  const snap = a.snap || null;
  const ltpLabel = a.marketOpen ? 'live' : 'last';
  const snapLtp = pos(snap?.ltp);
  const ticked = snapLtp > 0 && Number(snap?.ltp_ts) > 0 && !isTimestampStale(Number(snap?.ltp_ts), now);
  if (ticked) return { price: snapLtp, source: ltpLabel };
  const q = pos(a.quoteLtp);
  if (q > 0) return { price: q, source: ltpLabel };
  if (!a.marketOpen && snapLtp > 0) return { price: snapLtp, source: 'last' };
  const lim = a.limit === '' ? 0 : pos(a.limit);
  if (lim > 0) return { price: lim, source: 'limit' };
  return { price: null, source: 'none' };
}

/** Short operator-facing suffix for a drafted price, or '' when unknown. */
export function draftPriceNote(/** @type {{price:number|null, source:string}} */ r) {
  if (!r || r.price == null) return '';
  const p = Number(r.price);
  const txt = Number.isInteger(p) ? String(p) : p.toFixed(2);
  if (r.source === 'live') return ` @ live LTP ${txt}`;
  if (r.source === 'last') return ` @ last LTP ${txt}`;
  return ` @ ${txt}`;
}
