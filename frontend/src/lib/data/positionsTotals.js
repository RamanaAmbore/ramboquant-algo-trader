/**
 * positionsTotals.js — pure helpers for the Performance page positions /
 * summary TOTAL rows (2026-12-15, PLAN items 11a/11b/11e/12).
 *
 * No runes, no DOM — Vitest-able. The TOTAL row's two money legs are
 * injected by the caller from the shared stores (`positionsDayPnlStore`,
 * `portfolioAggregates.livePositionsPnlByAccount`) so the page can never
 * disagree with NavStrip / Pulse; the local row sum is only the fallback
 * when a store value is null (precedent: `makeHoldingsTotals`).
 *
 * PERCENT RULES (documented SSOT; the backend `_build_polars_summary`
 * uses the same Day-% denominator, Σ|prev_close × qty|):
 *  - TOTAL "Chg %"  = dayChangePct(TOTAL Market P&L, Σ positionPrevMv(row)).
 *    Flat (qty=0) rows have prev_mv 0 so they add to the numerator only
 *    through their realised day P&L (matches the backend summary). `null`
 *    when the denominator is not positive — never 0.
 *  - TOTAL "P&L %"  = Σ pnl of rows WITH a cost basis ÷ Σ |avg × qty| of
 *    those same rows. Flat rows (no basis) are excluded from BOTH sides so
 *    numerator and denominator cover the same rows. `null` when no row has
 *    a basis — never 0.
 */
import {
  aggregateDayPnlForPositions,
  dayChangePct,
  holdingDayPnl,
  positionPrevMv,
} from './nav.js';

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
 * Positions pinned TOTAL row.
 * @param {any[]} rows rows the grid actually shows
 * @param {{dayPnlTotal?: number|null, lifetimePnlTotal?: number|null}} [o]
 *   store-sourced totals for the same account scope; null → local row sum.
 * @returns {any|null}
 */
export function positionsTotalsRow(rows, { dayPnlTotal = null, lifetimePnlTotal = null } = {}) {
  if (!rows?.length) return null;
  const sum = (/** @type {string} */ f) => rows.reduce((s, r) => s + _n(r[f]), 0);
  const day = typeof dayPnlTotal === 'number' && Number.isFinite(dayPnlTotal)
    ? dayPnlTotal : aggregateDayPnlForPositions(rows);
  const life = typeof lifetimePnlTotal === 'number' && Number.isFinite(lifetimePnlTotal)
    ? lifetimePnlTotal : sum('pnl');
  const prevVal = rows.reduce((s, r) => s + (positionPrevMv(r) ?? 0), 0);
  const staleCount = rows.filter((r) => r?.baseline_stale === true).length;
  return {
    account: '',
    tradingsymbol: 'TOTAL',
    pnl: life,
    pnl_percentage: positionsPnlPct(rows),
    day_change_val: day,
    day_change_percentage: dayChangePct(day, prevVal),
    unrealised: sum('unrealised'),
    realised: sum('realised'),
    quantity: sum('quantity'),
    average_price: null,
    close_price: null,
    last_price: null,
    _baselineStaleCount: staleCount,
  };
}

/**
 * Holdings pinned TOTAL row. Every row's Day P&L is `holdingDayPnl(row)` (the
 * SAME canonical formula portfolioStore's `_holdTier2` uses) and the TOTAL is
 * the sum of exactly those figures, so the body rows always add up to TOTAL.
 * Percent rules: P&L % = pnl / inv_val, Day % = day / (cur_val - day); both
 * `null` (never 0) when the basis is not positive.
 * @param {any[]} rows rows the grid actually shows
 * @returns {any|null}
 */
export function holdingsTotalsRow(rows) {
  if (!rows?.length) return null;
  const sum = (/** @type {string} */ f) => rows.reduce((s, r) => s + _n(r[f]), 0);
  const pnl = sum('pnl');
  const cur = sum('cur_val');
  const inv = sum('inv_val');
  const day = rows.reduce((s, r) => s + holdingDayPnl(r), 0);
  return {
    account: '',
    tradingsymbol: 'TOTAL',
    pnl,
    pnl_percentage: inv > 0 ? (pnl / inv) * 100 : null,
    day_change_val: day,
    day_change_percentage: dayChangePct(day, cur - day),
    quantity: sum('quantity'),
    average_price: null,
    close_price: null,
    inv_val: inv,
    cur_val: cur,
  };
}

/**
 * Re-synthesize a summary-grid TOTAL from the already-filtered per-account
 * body rows (the server TOTAL is dropped under an account/country filter).
 * @param {'positions'|'holdings'} kind
 * @param {any[]} body
 * @returns {any[]} [] or one TOTAL row
 */
export function summaryTotalFromBody(kind, body) {
  if (!body?.length) return [];
  const sum = (/** @type {string} */ f) => body.reduce((s, r) => s + _n(r[f]), 0);
  const pnl = sum('pnl');
  const day = sum('day_change_val');
  if (kind === 'positions') {
    return [{
      account: 'TOTAL', pnl, day_change_val: day,
      day_prev_val: sum('day_prev_val'),
      day_change_percentage: dayChangePct(day, sum('day_prev_val')),
    }];
  }
  const inv = sum('inv_val');
  const cur = sum('cur_val');
  return [{
    account: 'TOTAL', inv_val: inv, cur_val: cur, pnl, day_change_val: day,
    pnl_percentage: inv > 0 ? (pnl / inv) * 100 : null,
    day_change_percentage: dayChangePct(day, cur - day),
  }];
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
