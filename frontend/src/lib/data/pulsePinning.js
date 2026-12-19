// Pure pin/sort helpers extracted verbatim from MarketPulse.svelte (no behaviour change).

// Pinned-top group — any watchlist row whose underlying is in
// this set bypasses column sort via ag-Grid's pinnedTopRowData.
// Display order within the pinned block is operator-meaningful:
// broad indices first, narrowing down, then BSE, volatility,
// currency, and finally commodities (precious → energy → base).
// Operator can detach individual rows via the ⋯ context menu.
export const PIN_ORDER = {
  // ── Indices ── operator-preferred sequence (Nifty 50 first as
  // broad benchmark, Sensex as the BSE counterpart, then Bank Nifty
  // for financials, Nifty IT for tech, broad mid + small caps,
  // VIX last as the volatility gauge). Less-frequented indices
  // (FinNifty, Nifty Next 50, Bankex) come after the canonical 7.
  NIFTY:        1,   // Nifty 50
  SENSEX:       2,   // BSE benchmark
  BANKNIFTY:    3,   // Bank Nifty
  NIFTYIT:      4,   // Nifty IT
  MIDCPNIFTY:   5,   // Mid Cap
  SMALLCAP:     6,   // Small Cap
  INDIAVIX:     7,   // Volatility
  // Less-frequented after the operator's preferred 7
  FINNIFTY:     8,
  NIFTYNXT50:   9,
  BANKEX:      10,
  // Slot 11-12 reserved for future indices
  // ── Currencies (NSE CDS) ──
  USDINR:      13,
  // ── Commodities (MCX): precious → energy → base ──
  GOLD:        14,
  GOLDM:       15,
  SILVER:      16,
  SILVERM:     17,
  SILVERMIC:   18,
  CRUDEOIL:    19,
  CRUDEOILM:   20,
  NATURALGAS:  21,
  COPPER:      22,
};
export const PINNED_INDEX_UNDERLYINGS = new Set(Object.keys(PIN_ORDER));
export function pinRank(r) {
  return PIN_ORDER[String(r.underlying || '').toUpperCase()] ?? 999;
}
// Pinned-area sub-category for visual grouping (indices / forex /
// commodity). Ranks 1-9 = indices (incl. VIX); rank 10 = forex
// (USDINR); 11-19 = commodity. Each sub-group gets a thin amber
// top-border on its first row to visually separate from the prior
// group. Operator sees three distinct mini-sections at the top:
//   INDICES   — NIFTY, BANKNIFTY, …, INDIA VIX
//   FOREX     — USDINR (and any future currency pairs)
//   COMMODITY — GOLD, SILVER, CRUDE, …
export function pinCategory(rank) {
  if (rank <= 12) return 'idx';
  if (rank === 13) return 'fx';
  if (rank <= 29) return 'commodity';
  return 'other';
}
// ── mainRows sort helpers (module-level pure fns, no reactive deps) ───────
// Extracted from the $derived.by body to reduce cyclomatic complexity
// (sort comparator was CC 13; now mainRows derived is CC 3).

// Sub-group order WITHIN the Movers major — underlying first
// (most-actively-traded, F&O-eligible names), then large_cap → midcap →
// smallcap. Unknown / null sub-groups go last.
const _MOVER_GROUP_ORDER     = { underlying: 0, large_cap: 1, midcap: 2, smallcap: 3 };
// Direction order: Winners first, Losers second.
const _MOVER_DIRECTION_ORDER = { winners: 0, losers: 1 };

function _mrUgKey(r) { return String(r.underlying || r.tradingsymbol || '').toUpperCase(); }
function _mrTier(r) {
  if (r.kind === 'spot')                       return 0;
  if (r.kind === 'fut' || r.kind === 'mcx')    return 1;
  if (r.kind === 'opt')                        return 2;
  return 3;
}
function _mrMgOrder(r) {
  return r._majorGroup === 'movers' ? (_MOVER_GROUP_ORDER[r._moverGroup] ?? 9) : -1;
}
function _mrMdOrder(r) {
  return r._majorGroup === 'movers' ? (_MOVER_DIRECTION_ORDER[r._moverDirection] ?? 9) : -1;
}
// Sort: major → direction (Movers) → sub-group (Movers) → biggest
// mover first → underlying-group → anchor-before-options → symbol.
// Why underlying-group over alphabetic? Anchors (spot/fut stubs) carry
// tradingsymbol that differs from underlying — sorting by underlying
// keeps them contiguous with their options block.
export function compareMainRows(a, b, groupOrder) {
  const moA = a._majorOrder ?? 99, moB = b._majorOrder ?? 99;
  if (moA !== moB) return moA - moB;
  const mdA = _mrMdOrder(a), mdB = _mrMdOrder(b);
  if (mdA !== mdB) return mdA - mdB;
  const mgA = _mrMgOrder(a), mgB = _mrMgOrder(b);
  if (mgA !== mgB) return mgA - mgB;
  if (a._majorGroup === 'movers' && b._majorGroup === 'movers') {
    const pA = Math.abs(Number(a._mover_change_pct) || Number(a.change_pct) || 0);
    const pB = Math.abs(Number(b._mover_change_pct) || Number(b.change_pct) || 0);
    if (pA !== pB) return pB - pA;
  }
  const ua = _mrUgKey(a), ub = _mrUgKey(b);
  if (ua !== ub) {
    const ra = groupOrder[ua] ?? null, rb = groupOrder[ub] ?? null;
    if (ra !== null && rb !== null) return ra - rb;
    if (ra !== null) return -1;
    if (rb !== null) return  1;
    return ua.localeCompare(ub);
  }
  const ta = _mrTier(a), tb = _mrTier(b);
  if (ta !== tb) return ta - tb;
  return String(a.tradingsymbol || '').localeCompare(String(b.tradingsymbol || ''));
}
// Annotate first-row divider flags (major / direction / sub-group) in-place.
export function annotateMainRowFlags(rows) {
  let lastMajor = null, lastMoverDirection = null, lastMoverGroup = null;
  for (const r of rows) {
    r._majorFirst = (r._majorGroup !== lastMajor);
    lastMajor = r._majorGroup;
    if (r._majorGroup === 'movers') {
      r._moverDirectionFirst = (r._moverDirection !== lastMoverDirection);
      lastMoverDirection = r._moverDirection;
      // Reset sub-group tracker when direction flips so the first
      // sub-group of Losers gets its own divider.
      if (r._moverDirectionFirst) lastMoverGroup = null;
      r._moverGroupFirst = (r._moverGroup !== lastMoverGroup);
      lastMoverGroup = r._moverGroup;
    } else {
      r._moverDirectionFirst = false;
      r._moverGroupFirst = false;
    }
  }
}
