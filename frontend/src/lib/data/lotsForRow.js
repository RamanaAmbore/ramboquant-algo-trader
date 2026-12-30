// Shared "qty expressed in F&O lot units" helper used across the
// Pulse, Dashboard, and Performance grids so every page reads the
// same number for the same row.
//
// Rule (Operator: "you can keep qty as lot size as a separate column.
// if it is not an underlying show it as 0… similarly do it for option
// positions for other positions show it as 0. keep it consistent
// across all algo pages for holdings and positions."):
//
//   Holding on an F&O underlying (EQ row with options listed)
//       → qty_hold / underlying_lot
//   Position on a derivative contract (CE / PE / FUT)
//       → qty_pos / contract_lot
//   Cash equity position, non-F&O holding, watchlist row, TOTAL row
//       → 0
//
// One decimal place when fractional, integer when whole. 0 renders
// as a bare "0" so operators scanning the column can skip rows
// instantly.

import { getInstrument, getOptionUnderlyingLot } from '$lib/data/instruments';
import { legDisplayQty, legIsClosed, isFOSymbol } from '$lib/data/derivativesMath.js';
import { lotSizeFrom } from '$lib/data/lotSize.js';
import { closedContractsFor, closedLotsFor, closedDisplayContracts, closedEntryAvg } from '$lib/data/closedQty.js';

export { closedContractsFor, closedLotsFor };

/**
 * Normalize raw row quantities into {qPos, qHold} unsigned values.
 * MarketPulse splits pos vs hold; PerformancePage sends one `quantity`
 * field — fall through based on instrument type.
 * @param {any} row
 * @param {string|undefined|null} itype
 * @returns {{qPos: number, qHold: number}}
 */
function _normalizeQtys(row, itype) {
  const isDerivative = itype === 'CE' || itype === 'PE' || itype === 'FUT';
  const isEquityLike  = itype === 'EQ' || itype === '' || itype == null;
  const qPosRaw  = row.qty_pos != null  ? row.qty_pos  : (isDerivative ? row.quantity : 0);
  const qHoldRaw = row.qty_hold != null ? row.qty_hold : (isEquityLike  ? row.quantity : 0);
  return {
    qPos:  Number(qPosRaw)  || 0,
    qHold: Math.abs(Number(qHoldRaw) || 0),
  };
}

/**
 * Compute the raw (un-rounded) lot total for the given instrument.
 *
 * Derivative path: prefer `row.lots` (new backend field, integer lot count)
 * to avoid a division by lot_size that would be wrong when the instruments
 * cache is cold (inst?.ls === undefined → lot = 0 → returns 0).
 * Fallback: `qPos / lot` is correct when `lots` is absent and the cache is
 * warm — the backend now returns `quantity` as contracts uniformly, so
 * contracts / lot_size = lot count.
 *
 * 2026-09 Commit 9 investigation: `backend/api/schemas.py`'s `PositionRow`
 * (the live `/api/positions` response struct) does NOT have a `lots`
 * field — the `lots`/`lot_size` DB columns added by an earlier commit
 * ("add lots/lot_size fields") live on the internal `daily_book` table for
 * settlement bookkeeping, not on the response schema this fast path reads.
 * So `row?.lots` is never populated for a real broker position/holding row
 * — BUT `derivatives/pageLoad.js:buildCandidatePositions` DOES set
 * `.lots` on provisional (post-fill, pre-broker-refresh) and draft-store
 * rows, sourced from the LOCAL order-fill event Maps
 * (`getProvisionalPositions()`/`getDraftPositions()`), a genuinely
 * different pipeline than `/api/positions`. NOT removed — this fast path
 * is reachable for that narrower row set, just not for a live broker row.
 *
 * @param {string} sym
 * @param {string|undefined|null} itype
 * @param {number} qPos
 * @param {number} qHold
 * @param {any} inst
 * @param {any} row  - the original row (for the `lots` shortcut)
 * @returns {number|null} null = F&O row whose lot size is unknown
 */
function _computeLots(sym, itype, qPos, qHold, inst, row) {
  // `row.lots` is set by the backend ONLY for an F&O row, so it also marks a
  // derivative when the instruments cache is cold (itype unresolved).
  const isDerivative = itype === 'CE' || itype === 'PE' || itype === 'FUT' || row?.lots != null;
  if (isDerivative) {
    // Flat (closed) F&O row: show the ACTUAL closed lots (matched day /
    // overnight volume ÷ lot size), not the whole-life entry lots the
    // backend restores on `row.lots` (PLAN A3 item 14). Falls back to that
    // backend value inside closedLotsFor when no closed volume is known.
    if (qPos === 0) {
      const cl = closedLotsFor(row, inst);
      if (cl != null) return cl;
    }
    // Fast path: backend-supplied lot count (available when API returns
    // the new `lots` field — avoids division and instruments-cache miss).
    if (row?.lots != null) return Number(row.lots) || 0;
    if (qPos === 0) return 0;
    const lot = lotSizeFrom(inst, row);
    return lot > 0 ? qPos / lot : null; // unknown, never a false 0 (issue 187)
  }
  const lot = getOptionUnderlyingLot(sym);
  return (lot > 0 && qHold > 0) ? qHold / lot : 0;
}

/**
 * Display quantity for a MarketPulse/Performance position row — mirrors
 * `legDisplayQty` (derivativesMath.js, the derivatives Legs grid's own
 * SSOT) for a surface built on the unified Pulse row shape instead of a
 * candidate-leg object.
 *
 * Kite zeroes `quantity` (and `average_price`) once a position's net
 * qty hits zero, so `row.qty_pos` is a genuine 0 for a CLOSED F&O
 * position. The backend separately restores the entry lot count on
 * `PositionRow.lots` for exactly that case (`backend/api/schemas.py` —
 * "Entry lot count for a CLOSED (quantity == 0) F&O position" — None
 * for every other row). Before this fix the Pulse Qty/Lots columns
 * never read that restored value (mergePositionRows never threaded
 * `lots` onto the unified row at all), so a closed F&O leg showed Qty
 * blank/0 and Lots 0 while the derivatives Legs grid — which already
 * reads `c.lots` via `legDisplayQty`/`legLotsValue` — correctly showed
 * the real entry size. This restores parity.
 *
 * Base case is UNCHANGED from the original `qty_pos + qty_hold` sum
 * (never branches on instrument type to pick one or the other — a row
 * is either a position or a holding, never both, so summing both is
 * always safe and matches `lotsForRow`'s own "never both" convention).
 * Only overridden when that sum is genuinely 0 AND the backend-restored
 * `row.lots` marker is present — a signal that is, by the backend's own
 * contract above, NEVER set for an open position or a holding, so this
 * can never misfire and mask a real (non-derivative, or cold-instruments-
 * cache) open position's quantity the way branching on `itype` first
 * would have (an earlier draft of this fix did exactly that, and was
 * caught before shipping — a cold/unresolved instrument lookup must
 * never cause a real open qty_pos to be silently dropped).
 *
 * @param {any} row - unified MarketPulse row (qty_pos, qty_hold, lots)
 * @param {any} inst - caller's `getInstrument(symbol)` lookup, used only
 *   for the closed-F&O lot_size fallback below (never to pick qty_pos
 *   vs qty_hold — see the "Base case" paragraph above)
 * @returns {number}
 */
export function pulseDisplayQty(row, inst) {
  const raw = (Number(row?.qty_pos) || 0) + (Number(row?.qty_hold) || 0);
  if (raw !== 0) return raw;
  // Flat row: the ACTUAL closed contracts (PLAN A3 item 14) — matched
  // buy/sell volume, which is only > 0 when the row really traded both sides
  // (an F&O leg, or an equity MIS round trip: 2026-12-16 closed-row audit —
  // the equity row used to show a blank Qty while F&O showed its size).
  const closed = closedDisplayContracts(row);
  if (closed > 0) return closed;
  if (row?.lots == null) return raw;
  const lot = lotSizeFrom(inst, row);
  return lot > 0 ? Number(row.lots) * lot : raw;
}

/**
 * Display quantity for a RAW API position row (PerformancePage's `quantity`
 * column): the live quantity when open; for a flat F&O row, the closed
 * contracts — so Qty and Lots agree (Lots = this ÷ lot size). See
 * `pulseDisplayQty`.
 * @param {any} row
 * @returns {number}
 */
export function positionDisplayQty(row) {
  const q = Number(row?.quantity) || 0;
  if (q !== 0 || !row || row._isTotal) return q;
  const sym = String(row.tradingsymbol || '').toUpperCase();
  return pulseDisplayQty(row, sym ? getInstrument(sym) : null);
}

/**
 * Compute the lot-count for a holdings/positions row.
 * Accepts either:
 *   - the unified MarketPulse row shape (tradingsymbol, qty_pos, qty_hold, _isTotal)
 *   - the raw API row shape (tradingsymbol, quantity, _isTotal)
 *
 * For the raw shape we use `quantity` as both pos and hold (the row
 * is either a position OR a holding, never both) and infer which by
 * the instrument type.
 *
 * @param {any} row
 * @returns {number|null} lot count; null for TOTAL rows and unknown lot size
 */
export function lotsForRow(row) {
  if (!row || row._isTotal) return null;
  const sym = String(row.tradingsymbol || '').toUpperCase();
  if (!sym) return 0;
  const inst  = getInstrument(sym);
  const itype = inst?.t;
  // Cold instruments cache: a dated F&O symbol is still a derivative, never a
  // cash holding (which read as a false 0 lots).
  const kind = !itype && isFOSymbol(sym) ? 'FUT' : itype;
  const { qPos, qHold } = _normalizeQtys(row, kind);
  const total = _computeLots(sym, kind, qPos, qHold, inst, row);
  return total == null ? null : Math.round(total * 10) / 10;
}

/**
 * Lots value for the derivatives Candidates/Legs grid's own Lots column —
 * extracted VERBATIM (2026-11, no formula changes) from
 * CandidateLegRow.svelte's existing proxy-beta-scaling branch (a proxy ETF
 * leg like GOLDBEES scaled into the hedged root's own lot units) and its
 * plain `lotsForRow(...)` branch for every other row. Shared by the cell
 * render AND a column-sort accessor so they can never disagree.
 *
 * Mirrors the cell's own "waiting on spot" convention: the proxy branch
 * returns `null` (renders '—') when the scaled lot count isn't yet a
 * positive number; the plain branch returns `lotsForRow()`'s own value
 * as-is, including a genuine `0`.
 *
 * `proxyRow` is the caller's own `getProxyRow(c.symbol, c.proxy_for)`
 * lookup — this function deliberately does NOT import `hedgeProxies.js`
 * itself: that module's top-level `import { fetchHedgeProxies } from
 * '$lib/api'` chain reaches `stores.js` → `activityStore.svelte.js`
 * (a rune-using `.svelte.js` module), which throws under Vitest the
 * instant anything imports it (same constraint documented on
 * `legLiveLtp` above). `lotsForRow.js` is imported directly by its own
 * Vitest suite, so it must stay free of that chain.
 *
 * @param {any} c - candidate leg row
 * @param {any} strategy - current strategy object (for proxy spot math)
 * @param {any} [proxyRow] - caller's `getProxyRow(c.symbol, c.proxy_for)`, when `c.proxy_for` is set
 * @returns {number | null}
 */
export function legLotsValue(c, strategy, proxyRow) {
  if (c.proxy_for) {
    const effQty = proxyEffQty(c, strategy, proxyRow);
    const targetLot = getOptionUnderlyingLot(c.proxy_for);
    const targetLots = targetLot > 0 ? effQty / targetLot : 0;
    return targetLots > 0 ? targetLots : null;
  }
  // Closed F&O leg: the actual closed lots (PLAN A3 item 14). Same rounding
  // as lotsForRow. Open legs and eq legs take the unchanged path below.
  if (c.kind !== 'eq' && legIsClosed(c)) {
    const sym = String(c.symbol || '').toUpperCase();
    const cl = closedLotsFor(c, sym ? getInstrument(sym) : null);
    if (cl != null) return Math.round(cl * 10) / 10;
  }
  const displayQty = legDisplayQty(c);
  return lotsForRow({ tradingsymbol: c.symbol, quantity: displayQty, lots: c.lots ?? null });
}

/**
 * Beta-scaled effective quantity (in TARGET-root units) for a proxy ETF
 * leg — e.g. 1500 GOLDBEES β-scaled against GOLD's own spot/lot. This is
 * the exact intermediate `legLotsValue()` divides by `targetLot` to get a
 * displayed lot count; extracted (2026-12) so a presentational surface
 * that wants to describe the SAME number in a tooltip (the Candidates
 * grid's PROXY badge) calls this one pure function instead of
 * re-deriving its own copy, which had silently drifted onto a different
 * raw-qty source (`c.qty`/`c.opening_qty` instead of `legDisplayQty(c)`)
 * and could disagree with the Lots column for a closed/partial leg.
 *
 * Deliberately distinct from `derivativesMath.js:equityLinearLeg()` —
 * that function ALSO requires a finite `avg_cost` (it returns an
 * effective {qty,cost} pair for payoff/Greeks pricing) and returns
 * `null` without one. This helper has no cost dependency: it is a pure
 * qty/price/beta ratio, used only for display (lot count, PROXY badge
 * text), never for pricing.
 *
 * @param {any} c - candidate leg row (proxy ETF leg, `c.proxy_for` set)
 * @param {any} strategy - current strategy object (for proxy spot math)
 * @param {any} [proxyRow] - caller's `getProxyRow(c.symbol, c.proxy_for)`
 * @returns {number} 0 when the proxy LTP or target spot isn't available yet
 */
export function proxyEffQty(c, strategy, proxyRow) {
  const displayQty = legDisplayQty(c);
  const targetSpot = Number(strategy?.spot) || 0;
  const proxyLtp = Number(c.ltp) || 0;
  const beta = proxyRow?.beta != null ? Number(proxyRow.beta) : 1.0;
  return (targetSpot > 0 && proxyLtp > 0)
    ? (beta * Math.abs(displayQty) * proxyLtp) / targetSpot : 0;
}

/**
 * Format a lots value for grid display.
 *   null      → ''   (TOTAL row, blank)
 *   0         → '0'
 *   integer N → 'N'
 *   fraction  → toFixed(1)
 * @param {number|null|undefined} value
 */
export function fmtLots(value) {
  if (value == null) return '';
  if (value === 0) return '0';
  return value % 1 === 0 ? String(value) : value.toFixed(1);
}

/**
 * Display Avg for a RAW API position row: the broker avg when present, the
 * derived closed-lot entry avg for a flat row Kite zeroed (closedEntryAvg),
 * else null (blank, never a fabricated 0 on a flat row).
 * @param {any} row
 * @returns {number|null}
 */
export function positionDisplayAvg(row) {
  const avg = Number(row?.average_price);
  if (row?._isTotal) return row?.average_price ?? null;
  if (Number(row?.quantity) !== 0) return row?.average_price ?? null;
  if (avg > 0) return avg;
  return closedEntryAvg(row)?.avg ?? null;
}
