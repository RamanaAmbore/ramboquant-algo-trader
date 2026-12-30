/**
 * positionsTotals.js — pure helpers for the Performance page positions /
 * summary TOTAL rows (2026-12-15, PLAN items 11a/11b/11e/12).
 *
 * No runes, no DOM — Vitest-able. Every money figure comes from the selected
 * rows (bookRows.js), so the page cannot disagree with NavStrip / Pulse.
 *
 * PERCENT RULES:
 *  - TOTAL "Day %"  = Σ Day P&L / Σ previous value (`_prev_mv`); `null` when
 *    the denominator is not positive — never 0.
 *  - Positions TOTAL "P&L %" = Σ pnl of rows WITH a cost basis / Σ |avg × qty|
 *    of those same rows; `null` when no row has a basis.
 */
import { sumRows } from './bookRows.js';

const _n = (/** @type {any} */ v) => (Number.isFinite(Number(v)) ? Number(v) : 0);

/**
 * Unique grid row identity. Backend returns one row per product, so the
 * same symbol under MIS + NRML must not collapse. `product` is appended
 * only when present (holdings rows have none → key unchanged).
 * @param {any} r
 * @returns {string|null}
 */
export function perfRowKey(r) {
  if (!r) return null;
  if (r.tradingsymbol) {
    return `${r.account}|${r.tradingsymbol}${r.product ? `|${r.product}` : ''}`;
  }
  return r.account ?? null;
}

/** P&L % basis rule — see file header. @param {any[]} rows @returns {number|null} */
export function positionsPnlPct(rows) {
  let num = 0;
  let basis = 0;
  for (const r of rows ?? []) {
    const b = Math.abs(_n(r.average_price)) * Math.abs(_n(r.quantity));
    if (b > 0) {
      basis += b;
      num += _n(r.pnl);
    }
  }
  return basis > 0 ? (num / basis) * 100 : null;
}

/**
 * Positions pinned TOTAL row: `sumRows` over the rows the grid shows.
 * @param {any[]} rows selected grid rows (bookRows.gridPositionRow)
 * @returns {any|null}
 */
export function positionsTotalsRow(rows) {
  if (!rows?.length) return null;
  const sum = (/** @type {string} */ f) => rows.reduce((s, r) => s + _n(r[f]), 0);
  const t = sumRows(rows);
  return {
    account: '',
    tradingsymbol: 'TOTAL',
    pnl: t.pnl,
    pnl_percentage: positionsPnlPct(rows),
    day_change_val: t.day_pnl,
    day_change_percentage: t.dayPct,
    unrealised: sum('unrealised'),
    realised: sum('realised'),
    quantity: sum('quantity'),
    average_price: null,
    close_price: null,
    last_price: null,
    _baselineStaleCount: rows.filter((r) => r?.baseline_stale === true).length,
  };
}

/**
 * Holdings pinned TOTAL row: `sumRows` over the rows the grid shows.
 * @param {any[]} rows selected grid rows (bookRows.gridHoldingRow)
 * @returns {any|null}
 */
export function holdingsTotalsRow(rows) {
  if (!rows?.length) return null;
  const t = sumRows(rows);
  return {
    account: '',
    tradingsymbol: 'TOTAL',
    pnl: t.pnl,
    pnl_percentage: t.pnl_pct,
    day_change_val: t.day_pnl,
    day_change_percentage: t.dayPct,
    quantity: rows.reduce((s, r) => s + _n(r.quantity), 0),
    average_price: null,
    close_price: null,
    inv_val: t.inv_val,
    cur_val: t.cur_val,
  };
}

/**
 * NAV-grid row cells: a row with no numeric data at all (disabled / never
 * fetched account) shows null → '—' instead of ₹0.00.
 * @param {any} r
 */
export function navRowHasData(r) {
  return ['nav_cash', 'nav_positions', 'holdings_mtm', 'nav'].some(
    (k) => typeof r?.[k] === 'number' && Number.isFinite(r[k]) && r[k] !== 0);
}
