// dteSlider.js — pure helpers for the Payoff chart's what-if days-to-expiry
// slider and the payoff DTE readout. DTE here is DECIMAL: hours left to the
// nearest selected expiry's own contract close / 24, shown to one decimal.
// Chip / legs labels elsewhere stay calendar days.
//
// Values are rounded UP to 0.1, so 0.0 appears only at the close and the 0.0
// what-if stays distinct from the live position while any time remains.
// `dte == null` (no strategy yet) stays null, never a fabricated 0.

import { fixedFmt } from '../format.js';
import { legDteDays } from './legsDecisionColumns.js';
import { isStockFoRoot, MCX_ALL_ROOTS, MCX_AGRI_COMMODITIES } from './underlyingRoots.js';

/**
 * Live fractional DTE from the clock to the expiry's own contract close (MCX
 * DST-aware / agri, index F&O 15:30, stock F&O 15:45), floored at 0. Falls
 * back to the response's `days_to_expiry` when the expiry is unknown.
 * @param {string|null|undefined} expiryIso
 * @param {string|null|undefined} underlying
 * @param {number} nowMs
 * @param {number|null|undefined} fallback
 * @returns {number|null|undefined}
 */
export function liveDteDays(expiryIso, underlying, nowMs, fallback) {
  const root = String(underlying || '').toUpperCase();
  const isMcx = MCX_ALL_ROOTS.has(root);
  const d = root ? legDteDays(expiryIso, nowMs, isStockFoRoot(root), isMcx,
    isMcx && MCX_AGRI_COMMODITIES.has(root)) : null;
  return d == null ? fallback : Math.max(0, d);
}

/**
 * DTE rounded up to one decimal, floored at 0.
 * @param {number|null|undefined} dte
 * @returns {number|null}
 */
export function ceilDte(dte) {
  if (dte == null || !Number.isFinite(dte)) return null;
  return Math.max(0, Math.ceil(dte * 10 - 1e-6) / 10);
}

/** @param {number|null|undefined} dte @returns {string} "1.0", "0.9", … or "—" */
export function formatDte(dte) {
  return fixedFmt(ceilDte(dte), 1);
}

/**
 * The slider has something to offer while any time remains.
 * @param {number|null|undefined} dte
 */
export function hasDteSliderRange(dte) {
  return (ceilDte(dte) ?? 0) > 0;
}

/**
 * Track upper bound: the whole day at/above the live DTE (so the live thumb
 * visibly moves with the clock), never below a committed what-if.
 * @param {number|null|undefined} dte
 * @param {number|null} [asOfDays]
 */
export function dteSliderMax(dte, asOfDays = null) {
  return Math.ceil(Math.max(ceilDte(dte) ?? 0, asOfDays ?? 0));
}

/**
 * A dragged slider value as the `as_of_days` request value. At or above the
 * live position it is `null` (live, follows the clock); anything below,
 * including 0.0, is a fixed what-if.
 * @param {number} value
 * @param {number|null|undefined} dte
 * @returns {number|null}
 */
export function resolveAsOfDaysForChange(value, dte) {
  const live = ceilDte(dte);
  return live != null && value >= live ? null : value;
}

/**
 * Displayed slider position: the committed what-if (never more than the time
 * actually left), else the live DTE.
 * @param {number|null|undefined} asOfDays
 * @param {number|null|undefined} dte
 * @returns {number}
 */
export function resolveSliderDisplayValue(asOfDays, dte) {
  const live = ceilDte(dte);
  if (asOfDays == null) return live ?? 0;
  return live == null ? asOfDays : Math.min(asOfDays, live);
}

/**
 * Vertical offset for the Today curve. At the live position it is the
 * broker-matched `liveOffset` (realised P&L plus market-minus-model
 * calibration). In what-if the calibration has no meaning and is dropped, but
 * realised P&L stays: the Today curve gets the SAME `expiryOffset` as the Exp
 * curve, so they coincide at 0.0 DTE.
 * @param {number|null|undefined} asOfDays
 * @param {number} liveOffset
 * @param {number} expiryOffset
 * @returns {number}
 */
export function todayCurveOffset(asOfDays, liveOffset, expiryOffset) {
  return asOfDays == null ? liveOffset : expiryOffset;
}
