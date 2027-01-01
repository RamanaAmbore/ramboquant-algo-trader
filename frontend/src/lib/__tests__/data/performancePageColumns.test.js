/**
 * PerformancePage column order, header names and TOTAL previous value.
 *
 * The column arrays live inside the component's <script>, so their order and
 * header names are read from the shipped source. Totals run through the real
 * row selector (bookRows.js), not a local copy of the formula (#187).
 */

import { describe, it, expect, beforeAll, afterAll } from 'vitest';
// @ts-ignore
import pageSrc from '$lib/PerformancePage.svelte?raw';
import { selectPosition, selectHolding, sumRows } from '$lib/data/bookRows.js';
import { setServerMarketStatus, _resetMarketStatusForTests } from '$lib/marketHours.js';

beforeAll(() => setServerMarketStatus(/** @type {any} */ ({ nse_open: true, nfo_open: true, mcx_open: true, any_open: true, is_holiday: false })));
afterAll(() => _resetMarketStatusForTests());

/** The source text of one column array. */
function colBlock(/** @type {string} */ start, /** @type {string} */ end) {
  const from = pageSrc.indexOf(start);
  return pageSrc.slice(from, pageSrc.indexOf(end, from));
}
const HOLDINGS_BLOCK = colBlock('const holdingsCols = [', '\n  ];');
const POSITIONS_BLOCK = colBlock('const positionsCols = $derived([', '\n  ]);');
const fieldsOf = (/** @type {string} */ block) => [...block.matchAll(/(?:field|colId): '(\w+)'/g)].map((m) => m[1]);
const headerOf = (/** @type {string} */ block, /** @type {string} */ field) =>
  block.match(new RegExp(`field: '${field}',\\s*headerName: '([^']+)'`))?.[1];

const HOLDINGS_FIELD_ORDER = fieldsOf(HOLDINGS_BLOCK);
const POSITIONS_FIELD_ORDER = fieldsOf(POSITIONS_BLOCK);

// ---------------------------------------------------------------------------
// holdingsCols structural tests
// ---------------------------------------------------------------------------

describe('PerformancePage holdingsCols — prev_close order + header name', () => {
  it('prev_close appears immediately after average_price', () => {
    const avgIdx   = HOLDINGS_FIELD_ORDER.indexOf('average_price');
    const closeIdx = HOLDINGS_FIELD_ORDER.indexOf('prev_close');
    expect(avgIdx,   'average_price not in expected order').not.toBe(-1);
    expect(closeIdx, 'prev_close not in expected order').not.toBe(-1);
    expect(closeIdx).toBe(avgIdx + 1);
  });

  it('prev_close appears BEFORE day_change_val', () => {
    const closeIdx  = HOLDINGS_FIELD_ORDER.indexOf('prev_close');
    const dayPnlIdx = HOLDINGS_FIELD_ORDER.indexOf('day_change_val');
    expect(closeIdx).not.toBe(-1);
    expect(dayPnlIdx).not.toBe(-1);
    expect(closeIdx).toBeLessThan(dayPnlIdx);
  });

  it('prev_close appears BEFORE pnl', () => {
    const closeIdx = HOLDINGS_FIELD_ORDER.indexOf('prev_close');
    const pnlIdx   = HOLDINGS_FIELD_ORDER.indexOf('pnl');
    expect(closeIdx).not.toBe(-1);
    expect(pnlIdx).not.toBe(-1);
    expect(closeIdx).toBeLessThan(pnlIdx);
  });

  it('prev_close headerName must be "P.Close" (not "Close")', () => {
    const expectedHeaderName = headerOf(HOLDINGS_BLOCK, 'prev_close');
    expect(expectedHeaderName).toBe('P.Close');
    expect(expectedHeaderName).not.toBe('Close');
  });
});

// ---------------------------------------------------------------------------
// positionsCols structural tests
// ---------------------------------------------------------------------------

describe('PerformancePage positionsCols — prev_close order + header name', () => {
  it('prev_close appears immediately after average_price', () => {
    const avgIdx   = POSITIONS_FIELD_ORDER.indexOf('average_price');
    const closeIdx = POSITIONS_FIELD_ORDER.indexOf('prev_close');
    expect(avgIdx,   'average_price not in expected order').not.toBe(-1);
    expect(closeIdx, 'prev_close not in expected order').not.toBe(-1);
    expect(closeIdx).toBe(avgIdx + 1);
  });

  it('prev_close appears BEFORE day_change_val', () => {
    const closeIdx  = POSITIONS_FIELD_ORDER.indexOf('prev_close');
    const dayPnlIdx = POSITIONS_FIELD_ORDER.indexOf('day_change_val');
    expect(closeIdx).not.toBe(-1);
    expect(dayPnlIdx).not.toBe(-1);
    expect(closeIdx).toBeLessThan(dayPnlIdx);
  });

  it('prev_close appears BEFORE pnl', () => {
    const closeIdx = POSITIONS_FIELD_ORDER.indexOf('prev_close');
    const pnlIdx   = POSITIONS_FIELD_ORDER.indexOf('pnl');
    expect(closeIdx).not.toBe(-1);
    expect(pnlIdx).not.toBe(-1);
    expect(closeIdx).toBeLessThan(pnlIdx);
  });

  it('prev_close headerName must be "P.Close" (not "Close")', () => {
    const expectedHeaderName = headerOf(POSITIONS_BLOCK, 'prev_close');
    expect(expectedHeaderName).toBe('P.Close');
    expect(expectedHeaderName).not.toBe('Close');
  });
});

// ---------------------------------------------------------------------------
// Positions TOTAL previous value: the settlement prev_close, never the
// broker's lagging close_price
// ---------------------------------------------------------------------------

const prevVal = (/** @type {any[]} */ rows) => sumRows(rows.map((r) => selectPosition(r))).prev_mv;

describe('PerformancePage positions TOTAL — previous value', () => {
  it('is prev_close x qty', () => {
    const rows = [
      { average_price: 100, last_price: 110, prev_close: 100, quantity: 10, pnl: 100, overnight_quantity: 10 },
    ];
    expect(prevVal(rows)).toBe(1000);
    expect(prevVal(rows)).toBe(rows[0].prev_close * rows[0].quantity);
  });

  it('does not depend on the broker close_price', () => {
    const rows = [
      { average_price: 105, last_price: 120, prev_close: 110, close_price: 0, quantity: 10,
        pnl: 150, overnight_quantity: 10 },
    ];
    expect(prevVal(rows)).toBe(1100);
    expect(rows[0].close_price * rows[0].quantity).toBe(0);
    expect(prevVal(rows)).not.toBe(0);
  });

  it('multiple rows sum correctly', () => {
    const rows = [
      { average_price: 100, last_price: 110, prev_close: 100, quantity: 10, pnl: 100 },
      { average_price: 200, last_price: 220, prev_close: 200, quantity: 5, pnl: 100 },
    ];
    expect(prevVal(rows)).toBe(2000);
  });
});

// ---------------------------------------------------------------------------
// Holdings TOTAL Day P&L: the selector's per-row figure, summed
// ---------------------------------------------------------------------------

const BOOK = [
  { exchange: 'NSE', quantity: 10, prev_close: 100, last_price: 100, day_change_val: 300 },
  { exchange: 'NSE', quantity: 10, prev_close: 100, last_price: 100, day_change_val: 200 },
];
const holdingsDay = (/** @type {any[]} */ rows, /** @type {number|null} */ tick) =>
  sumRows(rows.map((r) => selectHolding(r, tick))).day_pnl;

describe('PerformancePage holdings TOTAL — Day P&L', () => {
  it('a live tick takes priority over the broker day_change_val', () => {
    expect(holdingsDay(BOOK, 142.5)).toBe(850);
    expect(holdingsDay(BOOK, 142.5)).not.toBe(500);
  });

  it('without a tick it is the sum of day_change_val', () => {
    expect(holdingsDay(BOOK, null)).toBe(500);
  });

  it('a computed 0 is kept as 0, not replaced by day_change_val', () => {
    const rows = [{ exchange: 'NSE', quantity: 10, prev_close: 100, last_price: 101, day_change_val: 500 }];
    expect(holdingsDay(rows, 100)).toBe(0);
    expect(holdingsDay(rows, 100)).not.toBe(500);
  });
});
