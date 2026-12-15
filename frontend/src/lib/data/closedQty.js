// Closed-quantity helpers (2026-12-15, PLAN A3 item 14) — "a closed
// position should show the ACTUAL closed lots", not the whole-life entry
// lots the backend restores on `PositionRow.lots`.
//
// Pure, import-free so derivativesMath.js, expiryPnl.js and lotsForRow.js
// can all share it without an import cycle.
//
// Closed contracts for a position row = the matched buy/sell volume:
//   min( max(oq,0) + day_buy , max(-oq,0) + day_sell )
//   buys-side  = overnight long carry + today's buys
//   sells-side = overnight short carry + today's sells
// This is the round-trip volume that has been closed out, in the same
// units as `quantity` (contracts; MCX = lots × multiplier).
//
// Choice vs `splitClosedReopened`'s own per-piece sizing (documented):
//   - fully-closed row (broker qty 0): net = 0 so buys-side == sells-side
//     and this equals the quantity the (whole-position) closed-piece P&L
//     already covers.
//   - reopened row, oq == 0: min(dbq, dsq) — identical to the split.
//   - reopened row, oq != 0: the split sizes the closed piece's P&L on the
//     OVERNIGHT portion only (min(|oq|, closing-direction day qty)); the
//     intraday round-trip stays in the open piece. The split therefore
//     stamps `_closedQty` with that same overnight-portion size so the
//     closed piece's lots and P&L stay consistent. `closedContractsFor`
//     itself (min(B,S)) is the whole-row figure used for flat rows.
// Groww hardcodes overnight_quantity = 0, so a hidden overnight close can
// undersize this; the callers then fall back to the backend `lots`.

/**
 * @param {any} r - position row (raw API, normalised broker, or unified Pulse row)
 * @returns {number} closed contracts (>= 0)
 */
export function closedContractsFor(r) {
  const oq  = Number(r?.overnight_quantity ?? r?.overnight_qty) || 0;
  const dbq = Number(r?.day_buy_quantity)  || 0;
  const dsq = Number(r?.day_sell_quantity) || 0;
  const q = Math.min(Math.max(oq, 0) + dbq, Math.max(-oq, 0) + dsq);
  return q > 0 ? q : 0;
}

/**
 * Closed lots for a closed piece / flat row. `row.lot_size` is preferred
 * over the instruments cache so a cold cache cannot silently fall back to
 * a lot size of 1. Falls back to the backend-restored `row.lots`; null
 * when nothing is known.
 * @param {any} r
 * @param {{ls?: number}|null|undefined} inst
 * @returns {number|null}
 */
export function closedLotsFor(r, inst) {
  const stamped = r?._closedQty;
  const q = stamped != null ? Number(stamped) || 0 : closedContractsFor(r);
  const lot = Number(r?.lot_size) || Number(inst?.ls) || 0;
  if (q > 0 && lot > 0) return q / lot;
  return r?.lots != null ? Number(r.lots) : null;
}

/**
 * Closed contracts for display (stamped value first). 0 when unknown.
 * @param {any} r
 * @returns {number}
 */
export function closedDisplayContracts(r) {
  const stamped = r?._closedQty;
  return stamped != null ? (Number(stamped) || 0) : closedContractsFor(r);
}
