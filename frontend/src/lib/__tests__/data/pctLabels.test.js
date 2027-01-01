import { describe, it, expect } from 'vitest';
import { PCT_LABELS } from '$lib/data/pctLabels.js';
import { buildPulseColumnSets } from '$lib/data/pulseColumnSets.js';
import { mkLeftColDefs, mkPosSummaryCols, mkHoldSummaryCols } from '$lib/data/pulseColumns.js';

// @ts-ignore -- vite transforms only a literal import.meta.glob call
const SOURCES = /** @type {Record<string, string>} */ (import.meta.glob(
  ['/src/**/*.{svelte,js,ts}', '!/src/**/__tests__/**', '!/src/lib/data/pctLabels.js'],
  { query: '?raw', import: 'default', eager: true },
));

const stripComments = (s) => s
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/(^|[\s;{}(),])\/\/.*$/gm, '$1');

const HARDCODED = /\b(chg|day) ?%/i;

describe('PCT_LABELS', () => {
  it('names price change "Chg %" and day P&L over previous value "Day %"', () => {
    expect(PCT_LABELS).toEqual({ priceChange: 'Chg %', dayPnl: 'Day %' });
  });

  it('heads the price column and the day P&L columns', () => {
    const fmt = () => '';
    const o = { numericHdr: '', RA: '', pnlCellClass: fmt, dirCellClass: fmt, aggFmtGrid: fmt, pctFmtGrid: fmt };
    const col = (cols, field) => cols.find((c) => c.field === field).headerName;
    expect(col(mkLeftColDefs({ ...o, symColLeft: {}, sparkCol: {}, ltpCol: {}, prevCol: {}, openCol: {}, volCol: {}, oiCol: {} }), 'change_pct'))
      .toBe(PCT_LABELS.priceChange);
    for (const make of [mkPosSummaryCols, mkHoldSummaryCols]) {
      expect(col(make(o), 'day_change_percentage')).toBe(PCT_LABELS.dayPnl);
    }
  });

  it('heads a holdings symbol row as a price change and a positions row as day P&L', () => {
    const fmt = () => '';
    const { holdingsColDefs, positionsColDefs } = buildPulseColumnSets({
      numericHdr: '', RA: '', pnlCellClass: fmt, dirCellClass: fmt, aggFmtGrid: fmt, pctFmtGrid: fmt,
      numFmt: fmt, aggCompact: fmt, qtyFmt: fmt, symRenderer: fmt, symRendererRight: fmt, sparkRenderer: fmt,
    });
    const head = (cols) => cols.find((c) => c.colId === 'day_pnl_pct').headerName;
    expect(head(holdingsColDefs)).toBe(PCT_LABELS.priceChange);
    expect(head(positionsColDefs)).toBe(PCT_LABELS.dayPnl);
  });

  it('no file types either label itself', () => {
    expect(Object.keys(SOURCES).length).toBeGreaterThan(200);
    const offenders = Object.keys(SOURCES).filter((p) => HARDCODED.test(stripComments(SOURCES[p])));
    expect(offenders).toEqual([]);
  });
});
