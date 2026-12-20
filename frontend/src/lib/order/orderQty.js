// orderQty.js — the ONE place every order-status surface derives its displayed
// quantity from (OrderCard chip, ChaseCard rows/ghosts/pending rows, LogPanel
// order lines). All inputs are CONTRACTS (AlgoOrderInfo.quantity /
// OrderRow.quantity are normalized to contracts by the backend); lots are only
// ever a derived "N lots" hint = contracts / lot_size, never a stored unit.
//
// Operator 2026-12-16: "when you close partial positions, the order status
// ticket does not show the correct qty". Before this module the chase table
// printed the raw total (no filled progress, no remaining on a partly filled
// resting order) while OrderCard and LogPanel each re-derived their own text.

import { qtyFmt } from '$lib/format';

const TERMINAL = new Set(['COMPLETE', 'FILLED', 'REJECTED', 'CANCELLED', 'UNFILLED', 'CANCEL_FAILED']);
const num = (/** @type {any} */ v) => { const n = Number(v); return Number.isFinite(n) ? Math.abs(n) : 0; };

/**
 * @param {any} order  AlgoOrderInfo / OrderRow / ghost row
 * @param {{lotSize?: number|null}} [opts]
 * @returns {{total:number, filled:number, remaining:number, partial:boolean,
 *            terminal:boolean, showProgress:boolean, text:string, lots:number|null, lotsText:string}}
 */
export function orderQtyView(order, opts = {}) {
  const total = num(order?.quantity);
  const status = String(order?.status || '').toUpperCase();
  const terminal = TERMINAL.has(status);
  const hasFilledField = order?.filled_quantity != null && order.filled_quantity !== '';
  let filled = hasFilledField ? num(order.filled_quantity) : 0;
  if (!hasFilledField && (status === 'COMPLETE' || status === 'FILLED' || order?.fill_price != null)) filled = total;
  if (filled > total && total > 0) filled = total;
  // A broker row carries its own pending quantity; trust it when present.
  const remaining = order?.pending_quantity != null && order.pending_quantity !== '' && !terminal
    ? Math.min(total, num(order.pending_quantity))
    : Math.max(0, total - filled);
  const partial = filled > 0 && filled < total;
  const showProgress = filled > 0 || terminal;
  const text = showProgress ? `${qtyFmt(filled)}/${qtyFmt(total)}` : qtyFmt(total);
  const ls = Number(opts.lotSize) || 0;
  const lots = ls > 1 && total > 0 && total % ls === 0 ? total / ls : null;
  return { total, filled, remaining, partial, terminal, showProgress, text, lots,
    lotsText: lots != null ? `${qtyFmt(lots)} lot${lots === 1 ? '' : 's'}` : '' };
}

/** Compact text for a one-line log message: "50", or "30/50" when partly filled. */
export function orderQtyShort(order) {
  const v = orderQtyView(order);
  return v.partial ? `${qtyFmt(v.filled)}/${qtyFmt(v.total)}` : qtyFmt(v.total);
}
