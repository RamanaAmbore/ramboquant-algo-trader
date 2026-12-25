// orderLimits.js: the ONE frontend read of backend order caps and status sets.
// Values come from the generated registry JSON (backend/shared/order_limits.py
// via scripts/generate_exchange_artifacts.py); nothing here is hand-kept (#45).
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

/** Fills never need a positions refresh from a status event; the rest do. */
const _FILLED = new Set(['COMPLETE', 'FILLED']);
/** @param {any} status */
export const terminalNeedsPositionRefresh = (status) => {
  const s = String(status || '').toUpperCase();
  return ORDER_TERMINAL_STATUSES.has(s) && !_FILLED.has(s);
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
