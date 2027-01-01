// A symbol held in the book on a closed exchange shows the book's settled
// price in Pulse, never a tick left over from the session (#187).
import { segmentOpenForExchange } from '../marketHours.js';
import { dayChangePct } from './nav.js';
import { DEFAULT_CASH_EXCHANGE } from './exchangeDefaults.js';

const _sym = (/** @type {any} */ r) => String(r?.tradingsymbol || r?.symbol || '').toUpperCase();

/**
 * @param {any[]} rows broker position and holding rows
 * @returns {Map<string, {exch: string, ltp: number}>}
 */
export function settledBySymbol(rows) {
  const out = new Map();
  for (const r of rows ?? []) {
    const ltp = Number(r?.last_price);
    if (!(ltp > 0)) continue;
    out.set(_sym(r), {
      exch: String(r.exchange || DEFAULT_CASH_EXCHANGE).toUpperCase(),
      ltp,
    });
  }
  return out;
}

const _closed = (/** @type {{exch: string}|undefined} */ s) => !!s && !segmentOpenForExchange(s.exch);

/**
 * Put the settled price (and the change that goes with it) on merged rows that
 * carry a leftover one. Paper/sim and draft rows are left alone.
 * @param {any[]} rows
 * @param {ReturnType<typeof settledBySymbol>} settled
 */
export function applySettledLtp(rows, settled) {
  for (const row of rows) {
    if (row._nonLiveMode || row.source === 'draft') continue;
    const s = settled.get(_sym(row));
    if (!_closed(s) || Number(row.ltp) === s.ltp) continue;
    row.ltp = s.ltp;
    // The row's own previous close: a tick never moves it.
    const prev = Number(row.close) || 0;
    if (prev > 0) Object.assign(row, { change: s.ltp - prev, change_pct: dayChangePct(s.ltp - prev, prev) });
  }
}

/**
 * The live-tick map without closed book symbols, so the LTP cell falls back to
 * the row's settled price. Same object when nothing needs dropping.
 * @param {Record<string, number>} snap
 * @param {ReturnType<typeof settledBySymbol>} settled
 */
export function openTicksOnly(snap, settled) {
  let out = snap;
  for (const [sym, s] of settled) {
    if (!(sym in out) || !_closed(s)) continue;
    if (out === snap) out = { ...snap };
    delete out[sym];
  }
  return out;
}
