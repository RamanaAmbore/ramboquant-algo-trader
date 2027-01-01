// Pulse column-set assembly, extracted verbatim from MarketPulse.svelte's
// mountGrid() (no behaviour change). Pure construction: every live $state value
// the column closures read (flash sets, ltp snapshot, effective position key,
// per-row Exp P&L) is reached through a getter AT CALL TIME, so reassigned state
// is never captured stale.
import {
  mkSymColLeft, mkSymColRight, mkSparkCol,
  mkLtpCol, mkPrevCol, mkOpenCol, mkVolCol, mkOiCol, mkAcctColTrailing,
  mkLeftColDefs, mkRightColDefs,
} from '$lib/data/pulseColumns';
import { PCT_LABELS } from '$lib/data/pctLabels.js';
import { LABELS } from './columnLabels.js';

/**
 * Day P&L cell of the Pulse book grids. The pinned positions TOTAL is the
 * book's own total for the account filter; every other row, pinned holdings
 * included, shows its own figure (already computed from the filtered rows).
 * @param {any} p ag-Grid params
 * @param {() => number|null|undefined} bookTotal
 */
export function dayPnlCellValue(p, bookTotal) {
  if (p.node?.rowPinned && p.data?._majorGroup === 'positions') return bookTotal() ?? p.data?.day_pnl;
  return p.data?.day_pnl;
}

/**
 * @param {Record<string, any>} d  formatters/renderers/getters supplied by MarketPulse.svelte
 * @returns {{ leftColDefs: any[], rightColDefs: any[], holdingsColDefs: any[], positionsColDefs: any[] }}
 */
export function buildPulseColumnSets(d) {
  const {
    RA, numericHdr, numFmt, aggCompact, pctFmtGrid, aggFmtGrid, qtyFmt, lotsForRow, fmtLots,
    dirCellClass, pnlCellClass, symRenderer, symRendererRight, sparkRenderer,
    getMpFlash, getLtpFlashUp, getLtpFlashDown, getLiveLtpSnap, getExpPnlForRow, getEffPosKey, getBookDayTotal,
  } = d;
    // ─── Shared column shapes (built via pulseColumns.js factories) ─────
    // Accessor functions (`() => _ltpFlashUp` etc.) are mandatory for any
    // $state binding that is REASSIGNED (not just mutated) — the tick handler
    // does `_ltpFlashUp = new Set(...)` so a captured value would be stale.
    const _symColLeft       = mkSymColLeft({ symRenderer });
    const _symColRight      = mkSymColRight({ symRenderer: symRendererRight });
    const _sparkCol         = mkSparkCol({ sparkRenderer });
    const _ltpCol           = mkLtpCol({
      getLiveLtpSnap,
      getLtpFlashUp,
      getLtpFlashDown,
      numFmt, RA, numericHdr,
    });
    const _prevCol          = mkPrevCol({ RA, numericHdr, numFmt });
    const _openCol          = mkOpenCol({ RA, numericHdr, numFmt });
    const _volCol           = mkVolCol({ RA, numericHdr, aggCompact });
    const _oiCol            = mkOiCol({ RA, numericHdr, aggCompact });

    // ─── Left grid: Pinned / Watchlist / Movers ──────────────────
    const leftColDefs = mkLeftColDefs({
      symColLeft: _symColLeft, sparkCol: _sparkCol, ltpCol: _ltpCol,
      prevCol: _prevCol, openCol: _openCol, volCol: _volCol, oiCol: _oiCol,
      numericHdr, dirCellClass, pctFmtGrid,
      getMpFlash,
    });

    // ─── Right grid: Positions / Holdings ────────────────────────
    const _acctColTrailing  = mkAcctColTrailing({ RA });
    const rightColDefs = mkRightColDefs({
      symColRight: _symColRight, sparkCol: _sparkCol, ltpCol: _ltpCol,
      prevCol: _prevCol, openCol: _openCol, volCol: _volCol, oiCol: _oiCol,
      acctColTrailing: _acctColTrailing,
      RA, numericHdr,
      pnlCellClass, dirCellClass, pctFmtGrid, aggFmtGrid, numFmt, qtyFmt,
      lotsForRow, fmtLots,
      // 2026-09-27 audit fix: was positionsDerivedStore.byKey (firm-wide,
      // filter-unaware) — now account-filtered. 2026-10 Part A follow-up:
      // row-aware (_expPnlForRow resolves the row's own single account)
      // so a symbol split into N per-account rows doesn't show the full
      // cross-account total on every one of them.
      getExpPnlForRow,
      getMpFlash,
      getLtpFlashUp,
      getLtpFlashDown,
      getLiveLtpSnap,
    });
    // Patch the day_pnl column so the pinned positions TOTAL is the book's own
    // for positions rows, falling back to the row's own day_pnl (holdings).
    const _dayPnlColIdx = rightColDefs.findIndex(c => c.field === 'day_pnl');
    if (_dayPnlColIdx >= 0) {
      const _origDayPnlCol = rightColDefs[_dayPnlColIdx];
      rightColDefs[_dayPnlColIdx] = {
        ..._origDayPnlCol,
        valueGetter: p => dayPnlCellValue(p, () => getBookDayTotal(getEffPosKey())),
      };
    }

    const holdingsColDefs = (() => {
      const cols = rightColDefs.filter(c =>
        !['pos_state', 'exp_pnl', 'extrinsic', 'capt_pct', 'model_price', 'model_day_pnl'].includes(c.colId)
      ).map(c => {
        // Same name and tooltip as Positions. Cloned, not mutated:
        // positionsColDefs shares the same column objects.
        if (c.field === 'day_pnl') return {
          ...c, headerName: LABELS.dayPnl,
          headerTooltip: 'Day P&L shows "—" when daily_book has a snapshot gap for this position (broker confirms it carried over, but no baseline was found) — never a stale lifetime total.',
        };
        // A holdings row's figure is the symbol's price change, so it takes
        // that name (issue 206). Positions keep "Day %".
        if (c.colId === 'day_pnl_pct') return {
          ...c, headerName: PCT_LABELS.priceChange,
          headerTooltip: 'Price change against previous close. The TOTAL row is Day P&L over previous value.',
        };
        return c;
      });
      const lotsIdx   = cols.findIndex(c => c.colId === 'lots');
      const invValIdx = cols.findIndex(c => c.colId === 'inv_val');
      if (lotsIdx !== -1 && invValIdx !== -1 && lotsIdx !== invValIdx - 1) {
        const [lotsCol] = cols.splice(lotsIdx, 1);
        const newInvValIdx = cols.findIndex(c => c.colId === 'inv_val');
        cols.splice(newInvValIdx, 0, lotsCol);
      }
      return cols;
    })();
    const positionsColDefs = (() => {
      const cols = rightColDefs.filter(c =>
        !['pnl_per_share', 'inv_val', 'cur_val'].includes(c.colId)
      );
      // Day P&L / Day Mdl P&L / P&L right after Lots on the Positions
      // grid specifically (2026-12-09, operator: "Positions, I want to
      // see the columns after lots column. for holdings after quantity
      // column.") — mirrors the symmetric Lots-relocation reorder
      // `holdingsColDefs` already does above (Qty stays the quantity
      // column that precedes P&L there); this is the Positions-side half
      // of the same operator request. `rightColDefs`'s own base order
      // already puts the P&L cluster right after `qty_net` (shared with
      // Holdings, see above) — Positions additionally moves it earlier,
      // to right after `lots`, without disturbing Holdings' own order.
      const lotsIdx = cols.findIndex(c => c.colId === 'lots');
      const pnlColIds = ['day_pnl', 'model_day_pnl', 'pnl'];
      if (lotsIdx !== -1) {
        const moved = pnlColIds
          .map((id) => cols.findIndex(c => c.colId === id || c.field === id))
          .filter((idx) => idx !== -1)
          .sort((a, b) => a - b)
          .map((idx) => cols[idx]);
        const remaining = cols.filter((c) => !moved.includes(c));
        const newLotsIdx = remaining.findIndex(c => c.colId === 'lots');
        remaining.splice(newLotsIdx + 1, 0, ...moved);
        return remaining;
      }
      return cols;
    })();

  return { leftColDefs, rightColDefs, holdingsColDefs, positionsColDefs };
}
