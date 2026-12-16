/**
 * closedRowValues.test.js — closed (qty 0) position rows: every displayed
 * field on the Pulse Positions grid, the Performance grid helpers and the
 * Legs split pieces, against HAND-COMPUTED expectations (2026-12-16 audit).
 *
 * Cases (MCX GOLD options, lot 100, Kite shape: flat row => quantity 0,
 * average_price 0): same-day full close, overnight short closed, overnight
 * long closed, partial close, close+reopen, flip, expired, equity MIS.
 * Quality dims: SSOT (one pipeline: mergePositionRows -> finalizeRows ->
 * column getters; closedEntryAvg shared), perf (pure), stale (no per-surface
 * copies), reuse (real helpers, only instruments mocked), UX (blank not 0).
 */
import { describe, it, expect, vi } from 'vitest';

vi.mock('$lib/data/instruments', () => ({
  getInstrument: vi.fn((s) => (/\d(PE|CE)$/.test(s) ? { t: s.endsWith('PE') ? 'PE' : 'CE', ls: 100 }
    : /FUT$/.test(s) ? { t: 'FUT', ls: 100 } : null)),
  getOptionUnderlyingLot: vi.fn(() => 0),
}));

import { mkRightColDefs, mkExpPnlCol } from '../../data/pulseColumns.js';
import { mergePositionRows, finalizeRows, totalsRowFor } from '../../data/pulseUnified.js';
import { baseDayPnlForPosition } from '../../data/nav.js';
import { directional } from '../../format.js';
import { buildPositionRowFromBroker, splitClosedReopened } from '../../data/expiryPnl.js';
import { lotsForRow, positionDisplayQty, positionDisplayAvg } from '../../data/lotsForRow.js';
import { closedEntryAvg } from '../../data/closedQty.js';

const base = { account: 'ZG0790', exchange: 'MCX', product: 'NRML', realised: 0,
  day_change_val: 0, day_change_percentage: 0, pnl_percentage: 0 };
const opt = (n) => ({ symbol: n, tradingsymbol: n });

export const CASES = {
  // sold 300 @2100, bought 300 @2000 same day (direction not recoverable)
  sameDayFull: { ...base, ...opt('GOLD26DEC125000PE'), quantity: 0, average_price: 0, last_price: 2150, prev_close: 0,
    overnight_quantity: 0, day_buy_quantity: 300, day_buy_value: 600000, day_sell_quantity: 300, day_sell_value: 630000,
    pnl: 30000, unrealised: 30000, prev_settlement_pnl: null, lots: 3 },
  // short 300 carried @2200, prev_close 2000, bought back 300 @1900
  overnightShortClosed: { ...base, ...opt('GOLD26DEC126000PE'), quantity: 0, average_price: 0, last_price: 1950, prev_close: 2000,
    overnight_quantity: -300, day_buy_quantity: 300, day_buy_value: 570000, day_sell_quantity: 0, day_sell_value: 0,
    pnl: 90000, unrealised: 90000, prev_settlement_pnl: 60000, lots: 3 },
  // long 200 carried @2100, prev_close 2250, sold 200 @2300
  overnightLongClosed: { ...base, ...opt('GOLD26DEC127000CE'), quantity: 0, average_price: 0, last_price: 2310, prev_close: 2250,
    overnight_quantity: 200, day_buy_quantity: 0, day_buy_value: 0, day_sell_quantity: 200, day_sell_value: 460000,
    pnl: 40000, unrealised: 40000, prev_settlement_pnl: 30000, lots: 2 },
  // short 300 @2200, bought back 100 @1900, 200 still short, ltp 1950
  partialClose: { ...base, ...opt('GOLD26DEC128000PE'), quantity: -200, average_price: 2200, last_price: 1950, prev_close: 2000,
    overnight_quantity: -300, day_buy_quantity: 100, day_buy_value: 190000, day_sell_quantity: 0, day_sell_value: 0,
    pnl: 80000, unrealised: 80000, prev_settlement_pnl: 60000 },
  // expired worthless: long 100 @8, prev_close 5, ltp 0
  expired: { ...base, ...opt('GOLD26DEC120000PE'), quantity: 0, average_price: 0, last_price: 0, prev_close: 5,
    overnight_quantity: 100, day_buy_quantity: 0, day_sell_quantity: 0, pnl: -800, unrealised: -800,
    prev_settlement_pnl: -300, lots: 1 },
  // equity MIS bought 10 @1280, sold 10 @1300
  equityMis: { ...base, ...opt('RELIANCE'), exchange: 'NSE', product: 'MIS', quantity: 0, average_price: 0, last_price: 1300,
    prev_close: 1290, overnight_quantity: 0, day_buy_quantity: 10, day_buy_value: 12800, day_sell_quantity: 10,
    day_sell_value: 13000, pnl: 200, unrealised: 200, prev_settlement_pnl: null },
};

function pulseRow(r) {
  const byKey = {};
  mergePositionRows(byKey, [r], true, {}, { snapOf: () => null, getInst: null, baseDayPnlForPosition });
  finalizeRows(byKey, { directional, leadAccount: () => null, acctColor: () => null });
  return Object.values(byKey)[0];
}
const identity = (p) => p.value;
const cols = Object.fromEntries(mkRightColDefs({
  symColRight: {}, sparkCol: {}, ltpCol: {}, prevCol: {}, openCol: {}, volCol: {}, oiCol: {}, acctColTrailing: {},
  RA: 'r', numericHdr: 'h', pnlCellClass: () => '', dirCellClass: () => '', pctFmtGrid: /** @type {any} */ (identity), aggFmtGrid: /** @type {any} */ (identity),
  numFmt: /** @type {any} */ (identity), qtyFmt: (/** @type {any} */ v) => v, lotsForRow, fmtLots: (/** @type {any} */ v) => v,
}).filter((c) => c.colId || c.field).map((c) => [c.colId || c.field, c]));
const cell = (row, id) => { const c = cols[id]; const p = { data: row, value: row[c.field] }; return c.valueGetter ? c.valueGetter(p) : p.value; };

describe('Pulse Positions grid — closed rows', () => {
  it('same-day full close: size, P&L, no phantom Avg/%', () => {
    const row = pulseRow(CASES.sameDayFull);
    expect(cell(row, 'qty_net')).toBe(300);
    expect(cell(row, 'lots')).toBe(3);
    expect(row.day_pnl).toBe(30000);
    expect(row.pnl).toBe(30000);
    expect(cell(row, 'overnight_qty')).toBeNull();
    expect(row.avg_combined).toBeNull();           // direction unrecoverable -> blank, not a guess
    expect(cell(row, 'pnl_pct')).toBeNull();
  });
  it('overnight short closed: Avg=entry 2200, P&L% on entry cost, Chg% on yesterday value', () => {
    const row = pulseRow(CASES.overnightShortClosed);
    expect(row.avg_combined).toBeCloseTo(2200, 6);
    expect(cell(row, 'qty_net')).toBe(300);
    expect(cell(row, 'lots')).toBe(3);
    expect(row.day_pnl).toBe(30000);               // (2000-1900)*300
    expect(row.pnl).toBe(90000);                   // (2200-1900)*300
    expect(cell(row, 'overnight_qty')).toBe(-300);
    expect(cell(row, 'pnl_pct')).toBeCloseTo(90000 / (2200 * 300) * 100, 6);
    expect(cell(row, 'day_pnl_pct')).toBeCloseTo(30000 / (2000 * 300) * 100, 6);
  });
  it('overnight long closed: Avg=entry 2100', () => {
    const row = pulseRow(CASES.overnightLongClosed);
    expect(row.avg_combined).toBeCloseTo(2100, 6);
    expect(row.day_pnl).toBe(10000);               // (2300-2250)*200
    expect(cell(row, 'pnl_pct')).toBeCloseTo(40000 / (2100 * 200) * 100, 6);
    expect(cell(row, 'day_pnl_pct')).toBeCloseTo(10000 / (2250 * 200) * 100, 6);
  });
  it('partial close: open qty/lots/avg of the remainder, Day = closed 10,000 + open 10,000', () => {
    const row = pulseRow(CASES.partialClose);
    expect(cell(row, 'qty_net')).toBe(-200);
    expect(cell(row, 'lots')).toBe(-2);
    expect(row.avg_combined).toBe(2200);
    expect(row.day_pnl).toBe(20000);
    expect(row.pnl).toBe(80000);
  });
  it('expired: blank Avg (nothing derivable), Day/P&L from baseline, size = lots x lot', () => {
    const row = pulseRow(CASES.expired);
    expect(cell(row, 'qty_net')).toBe(100);
    expect(cell(row, 'lots')).toBe(1);
    expect(row.day_pnl).toBe(-500);
    expect(row.pnl).toBe(-800);
    expect(row.avg_combined).toBeNull();
  });
  it('equity MIS flat: size 10, lots 0, P&L 200, no Avg', () => {
    const row = pulseRow(CASES.equityMis);
    expect(cell(row, 'qty_net')).toBe(10);
    expect(cell(row, 'lots')).toBe(0);
    expect(row.day_pnl).toBe(200);
    expect(row.avg_combined).toBeNull();
  });
  it('a broker/snapshot avg > 0 on a flat row is never overridden', () => {
    const row = pulseRow({ ...CASES.overnightShortClosed, average_price: 2210 });
    expect(row.avg_combined).toBe(2210);
  });
});

describe('Exp P&L on a closed row (realised only) and its TOTAL', () => {
  const exp = mkExpPnlCol(() => ({ exp_pnl: 90000, extrinsic: 0 }), {});
  it('cell shows the realised amount for a closed position row, null for a holdings row', () => {
    const closed = pulseRow(CASES.overnightShortClosed);
    expect(exp.valueGetter({ data: closed })).toBe(90000);
    expect(exp.valueGetter({ data: { qty_pos: 0, qty_hold: 5, src: { h: true } } })).toBeNull();
  });
  it('TOTAL row includes the closed row exp_pnl', () => {
    const closed = pulseRow(CASES.overnightShortClosed);
    const t = totalsRowFor([closed], 'positions', 'TOTAL', { [closed.tradingsymbol]: { exp_pnl: 90000, extrinsic: 0 } });
    expect(t.exp_pnl).toBe(90000);
  });
});

describe('Performance grid helpers — closed rows', () => {
  it('Qty / Lots / Avg', () => {
    expect(positionDisplayQty(CASES.overnightShortClosed)).toBe(300);
    expect(lotsForRow(CASES.overnightShortClosed)).toBe(3);
    expect(positionDisplayAvg(CASES.overnightShortClosed)).toBeCloseTo(2200, 6);
    expect(positionDisplayAvg(CASES.overnightLongClosed)).toBeCloseTo(2100, 6);
    expect(positionDisplayAvg(CASES.sameDayFull)).toBeNull();
    expect(positionDisplayAvg(CASES.partialClose)).toBe(2200);
  });
  it('Pulse and Performance agree on the closed avg (one helper)', () => {
    for (const k of ['overnightShortClosed', 'overnightLongClosed']) {
      expect(pulseRow(CASES[k]).avg_combined).toBeCloseTo(positionDisplayAvg(CASES[k]), 9);
    }
  });
});

describe('cold instruments cache', () => {
  it('a flat F&O row with the backend lots marker still shows its lots (symbol unknown to the cache)', () => {
    const r = { ...CASES.overnightShortClosed, tradingsymbol: 'UNKNOWNCONTRACT', symbol: 'UNKNOWNCONTRACT' };
    expect(lotsForRow(r)).toBe(3);
  });
});

describe('closedEntryAvg — exact identities only', () => {
  it('returns null for ambiguous / mixed / open rows', () => {
    expect(closedEntryAvg(CASES.sameDayFull)).toBeNull();
    expect(closedEntryAvg(CASES.partialClose)).toBeNull();
    expect(closedEntryAvg({ ...CASES.overnightShortClosed, day_sell_quantity: 50 })).toBeNull();
    expect(closedEntryAvg({ ...CASES.overnightShortClosed, pnl: null })).toBeNull();
  });
});

describe('Legs split pieces — closed rows', () => {
  const split = (r) => splitClosedReopened(buildPositionRowFromBroker(r, 'live'));
  it('overnight short closed: one closed piece with entry avg, Day 30,000, realised model', () => {
    const [c] = split(CASES.overnightShortClosed);
    expect(c._splitTag).toBe('closed');
    expect(c.avg_cost).toBeCloseTo(2200, 6);
    expect(baseDayPnlForPosition(c)).toBe(30000);
    expect(c.pnl).toBe(90000);
    expect(c.model_day_pnl).toBe(30000);
    expect(c.model_day_pnl_basis).toBe('realised');
    expect(c._closedQty).toBe(300);
  });
  it('partial close: pieces sum to the row (Day 20,000, P&L 80,000); closed piece 10,000 / 30,000', () => {
    const [c, o] = split(CASES.partialClose);
    expect(baseDayPnlForPosition(c)).toBe(10000);
    expect(c.pnl).toBe(30000);
    expect(baseDayPnlForPosition(c) + baseDayPnlForPosition(o)).toBe(20000);
    expect(c.pnl + o.pnl).toBe(80000);
    expect(c._closedQty).toBe(100);
  });
  it('Pulse row Day == sum of Legs pieces Day for every closed case', () => {
    for (const k of Object.keys(CASES)) {
      const sum = split(CASES[k]).reduce((a, p) => a + baseDayPnlForPosition(p), 0);
      expect(pulseRow(CASES[k]).day_pnl, k).toBeCloseTo(sum, 6);
    }
  });
});
