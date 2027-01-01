// orderLimits.js: the ONE frontend home of order caps and status sets. Caps and
// the terminal/final sets come from the generated registry JSON
// (backend/shared/order_limits.py via scripts/generate_exchange_artifacts.py,
// #45); the screen-side open/filled/attention sets live below (#73).
import registry from '$lib/generated/exchanges.json';

const _lim = registry.order_limits;
const _st = registry.order_status;

/** Non-MCX F&O fat-finger cap in lots (opens only; closes are exempt). */
export const FO_FAT_FINGER_LOT_CAP = _lim.fo_fat_finger_lot_cap;
/** MCX/NCO hard cap in lots (opens only). */
export const MCX_MAX_LOTS = _lim.mcx_max_lots;

/** Statuses meaning "this order is finished" (broker + algo vocabulary). */
export const ORDER_TERMINAL_STATUSES = new Set(_st.terminal);
/** Statuses that accept no further write (FILLED, REJECTED). */
export const ORDER_FINAL_STATUSES = new Set(_st.final);

/** @param {any} status */
export const isTerminalStatus = (status) =>
  ORDER_TERMINAL_STATUSES.has(String(status || '').toUpperCase());

// ── Screen-side status sets (#73). The deliberately different sets keep their
// own names; do not merge them.
/** Working at the broker or in the algo book. */
export const ORDER_OPEN_STATUSES = new Set(['OPEN', 'TRIGGER PENDING', 'TRIGGER_PENDING']);
/** Broker (COMPLETE) and algo (FILLED) names for a fill. */
export const ORDER_FILLED_STATUSES = new Set(['COMPLETE', 'FILLED']);
/** Needs the operator: held for review, or a cancel that failed. */
export const ORDER_ATTENTION_STATUSES = new Set(['HELD', 'CANCEL_FAILED']);
/** May still be live: open, or a cancel that failed. */
export const ORDER_UNSETTLED_STATUSES = new Set([...ORDER_OPEN_STATUSES, 'CANCEL_FAILED']);
/** Reconcile is meaningful: unsettled, or partly filled. */
export const ORDER_RECONCILABLE_STATUSES = new Set([...ORDER_UNSETTLED_STATUSES, 'PARTIAL']);

const _has = (/** @type {Set<string>} */ set) => (/** @type {any} */ status) =>
  set.has(String(status || '').toUpperCase());
export const isOpenStatus = _has(ORDER_OPEN_STATUSES);
export const isFilledStatus = _has(ORDER_FILLED_STATUSES);
export const isAttentionStatus = _has(ORDER_ATTENTION_STATUSES);
export const isUnsettledStatus = _has(ORDER_UNSETTLED_STATUSES);
export const isReconcilableStatus = _has(ORDER_RECONCILABLE_STATUSES);

/** Fills never need a positions refresh from a status event; the rest do. */
/** @param {any} status */
export const terminalNeedsPositionRefresh = (status) => {
  const s = String(status || '').toUpperCase();
  return ORDER_TERMINAL_STATUSES.has(s) && !ORDER_FILLED_STATUSES.has(s);
};

/**
 * Lot-cap message for an OPEN order, or null. Mirrors the backend guards:
 * F&O non-MCX capped at FO_FAT_FINGER_LOT_CAP, MCX/NCO at MCX_MAX_LOTS.
 * @param {number} lots @param {number} lotSize @param {boolean} isCommodity
 */
export function lotCapMessage(lots, lotSize, isCommodity) {
  if (!(lotSize > 1)) return null;
  const cap = isCommodity ? MCX_MAX_LOTS : FO_FAT_FINGER_LOT_CAP;
  if (!(lots > cap)) return null;
  return `Refusing ${lots} lots — the ${cap}-lot safety cap prevents fat-finger errors. Reduce lots to ≤${cap}.`;
}
