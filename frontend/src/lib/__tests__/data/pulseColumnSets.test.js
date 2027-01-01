import { describe, it, expect, vi } from 'vitest';
vi.mock('$lib/data/positionsDayPnlStore.svelte.js', () => ({ positionsDayPnlStore: { filteredTotal: () => 42 } }));
import { buildPulseColumnSets } from '../../data/pulseColumnSets.js';

const id = (x) => x;
function deps(over = {}) {
  return {
    RA: 'ag-right-aligned-cell', numericHdr: 'ag-right-aligned-header',
    numFmt: id, aggCompact: id, pctFmtGrid: id, aggFmtGrid: id, qtyFmt: id,
    lotsForRow: () => 1, fmtLots: id,
    dirCellClass: () => '', pnlCellClass: () => '',
    symRenderer: id, symRendererRight: id, sparkRenderer: id,
    getMpFlash: () => null, getLtpFlashUp: () => new Set(), getLtpFlashDown: () => new Set(),
    getLiveLtpSnap: () => ({}), getExpPnlForRow: () => null, getEffPosKey: () => '',
    ...over,
  };
}

describe('buildPulseColumnSets', () => {
  it('returns the four column sets', () => {
    const r = buildPulseColumnSets(deps());
    for (const k of ['leftColDefs', 'rightColDefs', 'holdingsColDefs', 'positionsColDefs']) {
      expect(Array.isArray(r[k]) && r[k].length > 0).toBe(true);
    }
  });

  it('holdings drops F&O-only columns and relabels Day P&L; positions drops equity-only valuation cols', () => {
    const r = buildPulseColumnSets(deps());
    const hid = r.holdingsColDefs.map((c) => c.colId);
    for (const gone of ['pos_state', 'exp_pnl', 'capt_pct', 'model_price', 'model_day_pnl']) expect(hid).not.toContain(gone);
    const hd = r.holdingsColDefs.find((c) => c.field === 'day_pnl');
    expect(hd.headerName).toBe('Day P&L');
    const pid = r.positionsColDefs.map((c) => c.colId);
    for (const gone of ['pnl_per_share', 'inv_val', 'cur_val']) expect(pid).not.toContain(gone);
    // base definitions are not mutated by the holdings relabel
    const base = r.rightColDefs.find((c) => c.field === 'day_pnl');
    expect(base).not.toBe(hd);
    expect(base.headerName).toBe('Day P&L');
  });

  it('day_pnl valueGetter uses the row day_pnl and the filtered store total for the pinned positions row', () => {
    const r = buildPulseColumnSets(deps({ getEffPosKey: () => 'A|B', getBookDayTotal: () => 42 }));
    const col = r.rightColDefs.find((c) => c.field === 'day_pnl');
    expect(col.valueGetter({ data: { day_pnl: 5 }, node: {} })).toBe(5);
    expect(col.valueGetter({ data: { day_pnl: 9 }, node: { rowPinned: 'bottom' } })).toBe(9);
    // pinned positions TOTAL row resolves through the store (falls back to row value when store has none)
    expect(col.valueGetter({ data: { day_pnl: 3, _majorGroup: 'positions' }, node: { rowPinned: 'bottom' } })).toBe(42);
  });
});
