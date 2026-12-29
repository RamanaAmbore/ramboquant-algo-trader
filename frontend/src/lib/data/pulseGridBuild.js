// Pulse ag-Grid construction, extracted verbatim from MarketPulse.svelte's
// mountGrid() (no behaviour change). The bucket-grid factory takes the three
// component-bound handlers explicitly (getRowClass / onRowClicked /
// openContextMenu) so nothing here closes over Svelte state.
import { createGrid } from 'ag-grid-community';
import { mkBaseGridOpts, syncGridRowHeightVar } from '$lib/data/algoGridUtils.js';
import { liftMaxWidth } from '$lib/data/columnWidths.js';
import {
  PULSE_DEFAULT_COL_DEF, PULSE_SORTING_ORDER,
  pulseRowId, summaryRowId, postSortGroups,
} from '$lib/data/pulseGridSetup';

// Factory: every per-bucket grid shares the same shape (height
// tracks, getRowClass, sort + resize defaults, click handlers).
// Only columnDefs / emptyMsg / pinnedBottom / extraOpts vary per bucket.
// extraOpts is spread last so callers can override any default.
export function createBucketGrid(el, columnDefs, emptyMsg, pinnedBottom = [], extraOpts = {}, { getRowClass, onRowClicked, openContextMenu }) {
  const grid = createGrid(el, {
    theme: 'legacy',
    columnDefs: liftMaxWidth(columnDefs),
    rowData: [],
    pinnedBottomRowData: pinnedBottom,
    getRowId: pulseRowId,
    defaultColDef: PULSE_DEFAULT_COL_DEF,
    sortingOrder: PULSE_SORTING_ORDER,
    overlayNoRowsTemplate:
      `<span style="font-size: var(--fs-md);color:var(--c-muted)">${emptyMsg}</span>`,
    domLayout: 'normal',
    getRowClass,
    // Re-evaluated on every data change, unlike getRowClass.
    rowClassRules: { 'pos-closed': (p) => !!p.data?.src?.p && !p.data._isTotal && !Number(p.data.qty_pos) },
    // Keep underlyings + their options together as a block during
    // column sort. The TOTAL row + pinned-bottom rows ride
    // outside this since they're rendered via pinnedBottomRowData
    // (not in the sortable body).
    postSortRows: postSortGroups,
    // Mobile row-height bump (2026-10 fix) — was a hardcoded `28`,
    // bypassing the shared mkBaseGridOpts()/syncGridRowHeightVar()
    // helpers every other algo-palette grid uses, so Pulse never
    // got the mobile touch-target bump (confirmed live: stayed 28px
    // on mobile while NavBreakdown-based grids correctly bumped).
    // mkBaseGridOpts().rowHeight alone is reused (not the whole
    // object) so this factory's own defaultColDef/getRowId/etc.
    // stay exactly as they were.
    rowHeight: mkBaseGridOpts().rowHeight,
    // headerHeight mirrors rowHeight (2026-10-18 header=row parity fix) —
    // same mkBaseGridOpts() SSOT, pulled individually like rowHeight
    // above rather than spreading the whole object, for the same reason.
    headerHeight: mkBaseGridOpts().headerHeight,
    // animateRows: false (2026-09 fix) — ag-Grid defaults this to true,
    // which applies a 0.4s CSS transform transition (app.css's imported
    // ag-grid.css: `.ag-row-animation .ag-row { transition: transform
    // 0.4s, top 0.4s, opacity 0.2s }`) whenever the row set/order
    // changes — e.g. a holding added mid-session, or a poll refresh
    // that re-sorts. Confirmed live on dev.ramboq.com: clicking a
    // sortable header (or any row-order change from a poll) produces
    // up to two dozen row pairs within 3px of each other for ~1s
    // mid-transition — every cell in that slot shows both rows' values
    // overlapping. These bucket grids replace `rowData` wholesale on
    // every poll (`setGridOption('rowData', ...)`), so a legitimate
    // reorder is routine, not an edge case — the animation must be
    // off, not merely rare. Root cause predates 2026-09's cell-divider
    // border / trailing-account-column CSS changes (this factory has
    // had no animateRows override since the original per-bucket grid
    // split); those commits are not implicated.
    animateRows: false,
    onRowClicked,
    onCellContextMenu: (ev) => {
      if (!ev.data) return;
      // 2026-10-22 unification: right-click always opens the unified
      // SymbolContextMenu, draft rows included — "Select for clear" /
      // "Promote to real" are now menu items inside it (reversing the
      // round-2 behaviour where a draft row's right-click toggled
      // selection directly, bypassing any menu at all). Real rows were
      // already routed through openContextMenu; draft rows now share
      // the exact same call.
      openContextMenu(ev.event, ev.data);
    },
    ...extraOpts,
  });
  syncGridRowHeightVar(el, grid);
  return grid;
}

/**
 * Auto-height summary/funds grid (Positions Summary, Holdings Summary and
 * Funds all share this exact option shape; only the column defs differ).
 * @param {HTMLElement} el
 * @param {any[]} columnDefs
 */
export function createSummaryGrid(el, columnDefs) {
  const grid = createGrid(el, {
    theme: 'legacy',
    columnDefs: liftMaxWidth(columnDefs),
    rowData: [],
    getRowId: summaryRowId,
    defaultColDef: PULSE_DEFAULT_COL_DEF,
    sortingOrder: PULSE_SORTING_ORDER,
    domLayout: 'autoHeight',
    rowHeight: mkBaseGridOpts().rowHeight,
    // headerHeight mirrors rowHeight (2026-10-18 header=row parity fix) —
    // same mkBaseGridOpts() SSOT, pulled individually like rowHeight
    // above rather than spreading the whole object, for the same reason.
    headerHeight: mkBaseGridOpts().headerHeight,
  });
  syncGridRowHeightVar(el, grid);
  return grid;
}
