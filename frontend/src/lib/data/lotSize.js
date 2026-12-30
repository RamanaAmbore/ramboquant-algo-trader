// lotSize.js - the ONE lot-size precedence rule (issue 187). Pure and import-free so
// closedQty.js / lotsForRow.js / pulseTicketActions.js can share it.
//
// 1. the instruments-cache row's `ls`
// 2. the data row's `lot_size`
// 3. 0 = unknown. Never 1: a guessed 1 turns contracts into lots and sizes an
//    order `lot_size` times too large. Callers block or show "unknown" on 0.

/**
 * @param {{ls?: number|null}|null|undefined} inst
 * @param {{lot_size?: number|null}|null} [row]
 * @returns {number}
 */
export function lotSizeFrom(inst, row) {
  for (const v of [inst?.ls, row?.lot_size]) {
    const n = Number(v);
    if (Number.isFinite(n) && n > 0) return n;
  }
  return 0;
}
