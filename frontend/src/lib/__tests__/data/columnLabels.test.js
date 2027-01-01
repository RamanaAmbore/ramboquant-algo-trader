import { describe, it, expect } from 'vitest';
import { LABELS } from '$lib/data/columnLabels.js';
import { PILL_LABELS, POPUP_LABELS } from '$lib/data/pSlotLabels.js';
import { mkRightColDefs, mkPosSummaryCols, mkHoldSummaryCols, mkFundsCols } from '$lib/data/pulseColumns.js';

// @ts-ignore -- vite transforms only a literal import.meta.glob call
const SOURCES = /** @type {Record<string, string>} */ (import.meta.glob(
  ['/src/**/*.{svelte,js,ts}', '!/src/**/__tests__/**'],
  { query: '?raw', import: 'default', eager: true },
));

const clean = (s) => s
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/(^|[\s;{}(),])\/\/.*$/gm, '$1')
  .replace(/&amp;/g, '&');

// Retired NAMES only: an abbreviation of a current name is allowed.
const RETIRED = [
  /(?<!to-)\bmarket( day)? p&l/i,   // Day P&L (payoff lifetime: Mark P&L)
  /\btoday mtm\b/i,                 // Day P&L
  /\bp&l today\b/i,                 // Day P&L
  /\btotal p&l\b/i,                 // P&L
  /\bavailable cash['"],\s*key/i,   // Live Cash (the Performance "Avl.Cash" tooltip is another figure)
  /\b(Unr|R)ealized\b(?!\s*[(=.,])/,  // Realised / Unrealised
  /\b(un)?realized (p&l|today)\b|total realized:/i,
  />\s*avg cost\s*</i,             // Avg
  /\bcash avail\b/i,               // Live Cash
];

describe('column names', () => {
  it('holds one name per figure', () => {
    expect(LABELS).toEqual({
      dayPnl: 'Day P&L', dayModelPnl: 'Day Mdl P&L', pnl: 'P&L', markPnl: 'Mark P&L',
      modelPnl: 'Model P&L', liveCash: 'Live Cash', totalCash: 'Total Cash',
      openingBal: 'Opening Bal', availMargin: 'Avl.Margin', ltp: 'LTP', prevClose: 'P.Close',
    });
  });

  it('names the NavStrip P slots from the shared list', () => {
    expect(PILL_LABELS).toMatchObject({ market: LABELS.dayPnl, model: LABELS.dayModelPnl, lifetime: LABELS.pnl });
    expect(POPUP_LABELS.market).toBe(LABELS.dayPnl);
  });

  it('heads the Pulse grids with those names', () => {
    const fmt = () => '';
    const o = /** @type {any} */ ({ numericHdr: '', RA: '', pnlCellClass: fmt, dirCellClass: fmt, aggFmtGrid: fmt, pctFmtGrid: fmt,
      numFmt: fmt, aggCompact: fmt, qtyFmt: fmt });
    const head = (cols, field) => cols.find((c) => c.field === field).headerName;
    const right = mkRightColDefs({ ...o, symColRight: {}, sparkCol: {}, ltpCol: {}, prevCol: {} });
    expect(head(right, 'day_pnl')).toBe(LABELS.dayPnl);
    expect(head(right, 'model_day_pnl')).toBe(LABELS.dayModelPnl);
    expect(head(mkPosSummaryCols(o), 'day_pnl')).toBe(LABELS.dayPnl);
    expect(head(mkHoldSummaryCols(o), 'day_pnl')).toBe(LABELS.dayPnl);
    expect(head(mkFundsCols(o), 'cash_total')).toBe(LABELS.totalCash);
    expect(head(mkFundsCols(o), 'live_cash')).toBe(LABELS.liveCash);
  });

  it('the order ticket funds pill names its cash figure "Live Cash"', () => {
    expect(SOURCES['/src/lib/order/TicketFundsPill.svelte']).toContain('<span class="ot-funds-k">{LABELS.liveCash}</span>');
  });

  it('no file types a retired name', () => {
    expect(Object.keys(SOURCES).length).toBeGreaterThan(200);
    const offenders = Object.entries(SOURCES).flatMap(([p, s]) => {
      const text = clean(s);
      return RETIRED.filter((re) => re.test(text)).map((re) => `${p} ${re}`);
    });
    expect(offenders).toEqual([]);
  });
});
