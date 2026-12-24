/**
 * priceEstimate.js - the one "*" convention for estimated prices
 * (operator rule 2026-12-24: when a value cannot be found, show the best
 * estimate/proxy marked with a trailing "*", never blank, never as
 * confirmed). Same visual convention as the missing-FX-rate marker in
 * moneyFmt.js: a plain trailing "*", no extra CSS.
 *
 * SSOT: the backend sends `price_estimated` on PositionRow / HoldingRow;
 * symbolStoreArbitration binds it to the LTP write (a real tick or an
 * unflagged poll clears it), so `liveSnap(sym).price_estimated` is the
 * flag for the price currently held. Rows that never reach the store fall
 * back to their own flag via `rowPriceEstimated`.
 */

/** Snapshot reader registered by symbolStore.svelte.js at load (keeps this module
 *  free of $state so Vitest and plain .js column builders can import it). */
/** @type {(sym: string) => ({ltp?: any, price_estimated?: boolean}|null)} */
let _readSnap = () => null;
/** @param {(sym: string) => any} fn */
export function setEstSnapReader(fn) { _readSnap = fn; }

export const EST_MARK = '*';
export const EST_TIP = 'Estimated price (live price before the open / no settled close)';

/**
 * Append the marker once. Blank / dash / already-starred text is returned
 * unchanged so an FX-missing "*" and an estimate never render "**".
 * @param {string|null|undefined} text @param {boolean|null|undefined} est
 * @returns {string}
 */
export function withEstMark(text, est) {
  if (est !== true || text == null) return /** @type {string} */ (text);
  const t = String(text);
  if (t === '' || t === '—' || t.endsWith(EST_MARK)) return t;
  return t + EST_MARK;
}

/**
 * Tooltip for an estimated cell; `base` (an existing tooltip) is kept.
 * @param {boolean|null|undefined} est @param {string|null} [base]
 * @returns {string|null}
 */
export function estTip(est, base = null) {
  if (est !== true) return base;
  return base ? `${base} - ${EST_TIP}` : EST_TIP;
}

/**
 * Pure flag resolution: the store snapshot wins when it holds a price,
 * else the row's own flag.
 * @param {{ltp?: any, price_estimated?: boolean}|null|undefined} snap
 * @param {boolean|null|undefined} rowFlag
 * @returns {boolean}
 */
export function resolveEstimated(snap, rowFlag) {
  if (snap && snap.ltp != null) return snap.price_estimated === true;
  return rowFlag === true;
}

/**
 * Flag for a grid row (Pulse / Performance): store snapshot of its quote
 * symbol first, row flag fallback. A paper/sim synthetic row never reads
 * the store (its price is fabricated, not an estimate).
 * @param {any} data
 * @returns {boolean}
 */
export function rowPriceEstimated(data) {
  if (!data) return false;
  if (data._nonLiveMode) return data.price_estimated === true;
  const sym = String(data.quote_symbol || data.tradingsymbol || data.symbol || '').toUpperCase();
  return resolveEstimated(sym ? _readSnap(sym) : null, data.price_estimated);
}

/** @param {any} d row data @returns {boolean} the row's own flag (poll-sourced grids). */
export const ownFlag = (d) => d?.price_estimated === true;

/**
 * Wrap an ag-Grid valueFormatter so an estimated row's price (or the
 * day-change derived from it) gets the "*". TOTAL rows and empty values
 * are never marked.
 * @param {(p: any) => string} fmt @param {(d: any) => boolean} [flagOf]
 */
export const estFmt = (fmt, flagOf = ownFlag) => (/** @type {any} */ p) =>
  withEstMark(fmt(p), !p?.data?._isTotal && p?.value != null && flagOf(p.data));

/** ag-Grid tooltipValueGetter counterpart of `estFmt`. @param {(d: any) => boolean} [flagOf] */
export const estTipOf = (flagOf = ownFlag) => (/** @type {any} */ p) =>
  estTip(!p?.data?._isTotal && flagOf(p?.data));

/**
 * NAV chip flag: the stored `nav_daily` row of the CURRENT trading session
 * (GET /api/nav/ `price_estimated`) rests on an estimate. The live firm-nav
 * route does not carry the flag, and its `as_of` is a timestamp, so the
 * history row is matched by session date, never by the chip's label.
 * @param {Array<{as_of_date?: string, price_estimated?: boolean}>|null|undefined} rows
 * @param {string} sessionDate YYYY-MM-DD
 * @returns {boolean}
 */
export function navSessionEstimated(rows, sessionDate) {
  return Array.isArray(rows) && rows.some((r) => r?.as_of_date === sessionDate && r.price_estimated === true);
}
