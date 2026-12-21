import { describe, it, expect, vi, beforeEach } from 'vitest';

const created = [];
vi.mock('ag-grid-community', () => ({
  createGrid: vi.fn((el, opts) => { const g = { el, opts }; created.push(g); return g; }),
}));

import { createBucketGrid, createSummaryGrid } from '../../data/pulseGridBuild.js';

beforeEach(() => { created.length = 0; });

describe('pulseGridBuild', () => {
  it('bucket grid wires the supplied handlers and spreads extraOpts last', () => {
    const getRowClass = () => 'x';
    const onRowClicked = vi.fn();
    const openContextMenu = vi.fn();
    const el = /** @type {any} */ ({ style: { setProperty() {} }, querySelector: () => null, closest: () => null });
    const g = /** @type {any} */ (createBucketGrid(el, [{ field: 'a' }], 'empty msg', [{ id: 'T' }], { animateRows: true, extra: 1 },
      { getRowClass, onRowClicked, openContextMenu }));
    expect(g.opts.getRowClass).toBe(getRowClass);
    expect(g.opts.onRowClicked).toBe(onRowClicked);
    expect(g.opts.animateRows).toBe(true);
    expect(g.opts.extra).toBe(1);
    expect(g.opts.domLayout).toBe('normal');
    expect(g.opts.pinnedBottomRowData).toEqual([{ id: 'T' }]);
    expect(g.opts.overlayNoRowsTemplate).toContain('empty msg');
    g.opts.onCellContextMenu({ data: null, event: 1 });
    expect(openContextMenu).not.toHaveBeenCalled();
    g.opts.onCellContextMenu({ data: { a: 1 }, event: 'ev' });
    expect(openContextMenu).toHaveBeenCalledWith('ev', { a: 1 });
  });

  it('summary grid is auto-height with the shared summary row id', () => {
    const el = /** @type {any} */ ({ style: { setProperty() {} }, querySelector: () => null, closest: () => null });
    const g = /** @type {any} */ (createSummaryGrid(el, [{ field: 'a' }]));
    expect(g.opts.domLayout).toBe('autoHeight');
    expect(g.opts.rowData).toEqual([]);
    expect(typeof g.opts.getRowId).toBe('function');
  });
});
