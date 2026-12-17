/**
 * rowExchange.js — resolve the exchange of a grid/list row WITHOUT a silent
 * 'NFO' (or 'NSE') guess. A row's own `exchange` wins, then the instruments
 * cache row for its tradingsymbol; anything else is the explicit unresolved
 * value `''` that callers must surface (toast / disabled action) instead of
 * routing an order or watchlist add to a wrong segment.
 */
import { getInstrument } from '$lib/data/instruments';

/**
 * @param {{ exchange?: string|null, tradingsymbol?: string|null, symbol?: string|null }|null|undefined} row
 * @param {string} [sym] tradingsymbol when it is not on the row
 * @returns {string} UPPERCASE exchange, or '' when unresolved
 */
export function resolveRowExchange(row, sym) {
  const own = String(row?.exchange || '').trim().toUpperCase();
  if (own) return own;
  const s = String(sym || row?.tradingsymbol || row?.symbol || '').trim().toUpperCase();
  return s ? String(getInstrument(s)?.e || '').trim().toUpperCase() : '';
}
