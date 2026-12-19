// Model Day P&L across position lifecycles (2026-12-16 audit). Frontend half:
// the backend stamps `model_day_pnl` (+ `model_day_pnl_basis`); these tests
// pin how the frontend apportions / aggregates / labels it so a partial close,
// a full close, a reopen and a flip can never double count or masquerade as
// the actual Day P&L. Shapes follow a real prod /api/positions payload.
import { describe, it, expect } from 'vitest';
import { buildPositionRowFromBroker, splitClosedReopened } from '../../data/expiryPnl.js';
import { splitPairedLots } from '../../data/lotPairSplit.js';
import { baseDayPnlForPosition, sumModelDayPnl, modelDayPnlHasGap, modelDayPnlContribution } from '../../data/nav.js';
import { modelBasisTooltip } from '../../data/pulseColumns.js';

/** @param {any} o */
const raw = (o) => buildPositionRowFromBroker({
  account: 'T#####1', tradingsymbol: 'GOLD26DEC125000CE', exchange: 'MCX', product: 'NRML',
  average_price: 4000, ...o,
}, 'live');

describe('splitClosedReopened apportions model_day_pnl so the pieces sum to the row', () => {
  // live GOLD26DEC125000CE: oq -400, bought 100 back, q -300, actual day 706,850
  const partial = raw({
    quantity: -300, overnight_quantity: -400, day_buy_quantity: 100, day_buy_value: 100 * 2300,
    day_sell_quantity: 0, day_sell_value: 0, last_price: 2300, prev_close: 4158.5,
    prev_settlement_pnl: 199850, pnl: 906700, realised: 0, unrealised: 906700,
    model_day_pnl: 650000, model_day_pnl_basis: 'model',
  });

  it('partial close: closed piece = its own realised day P&L, open piece = row model - closed; sum == row model', () => {
    const pieces = splitClosedReopened(partial);
    expect(pieces).toHaveLength(2);
    const closed = pieces.find(p => p._splitTag === 'closed');
    const open = pieces.find(p => p._splitTag === 'open');
    expect(closed.model_day_pnl).toBeCloseTo(baseDayPnlForPosition(closed), 6);
    expect(closed.model_day_pnl_basis).toBe('realised');
    expect(open.model_day_pnl).toBeCloseTo(650000 - closed.model_day_pnl, 6);
    expect(closed.model_day_pnl + open.model_day_pnl).toBeCloseTo(650000, 6);
    // the pre-fix behaviour: both pieces carried the whole 650,000
    expect(closed.model_day_pnl + open.model_day_pnl).not.toBeCloseTo(1300000, 0);
  });

  it('row with NO model value: closed piece keeps its realised value, open piece stays null (never a guess)', () => {
    const pieces = splitClosedReopened({ ...partial, model_day_pnl: null, model_day_pnl_basis: null });
    expect(pieces.find(p => p._splitTag === 'open').model_day_pnl).toBeNull();
    expect(pieces.find(p => p._splitTag === 'closed').model_day_pnl).not.toBeNull();
  });

  it('unsplit row (no day trades) is returned untouched', () => {
    const r = raw({ quantity: -100, overnight_quantity: -100, last_price: 10, prev_close: 9, model_day_pnl: 5 });
    const out = splitClosedReopened(r);
    expect(out).toHaveLength(1);
    expect(out[0]).toBe(r);
    expect(out[0].model_day_pnl).toBe(5);
  });

  it('flip (long 100 -> short 100) splits and still sums to the row model', () => {
    const flip = raw({
      tradingsymbol: 'GOLD27FEBFUT', quantity: -100, overnight_quantity: 100,
      day_sell_quantity: 200, day_sell_value: 200 * 124000, day_buy_quantity: 0, day_buy_value: 0,
      last_price: 124333, prev_close: 127300, prev_settlement_pnl: -318300, pnl: -514800,
      average_price: 124000, model_day_pnl: -196500, model_day_pnl_basis: 'linear',
    });
    const pieces = splitClosedReopened(flip);
    expect(pieces.length).toBeGreaterThanOrEqual(1);
    const total = pieces.reduce((s, p) => s + (p.model_day_pnl ?? 0), 0);
    expect(total).toBeCloseTo(-196500, 6);
  });
});

describe('lotPairSplit prorates model_day_pnl (pieces sum to the row, no N-fold double count)', () => {
  it('a long split across two shorts keeps Σ model_day_pnl == original', () => {
    const base = { account: 'ACC1', exchange: 'MCX', pnl: 0, realised: 0, unrealised: 0, baseline_stale: false,
      is_orphan: false, pair_group_key: null, paired_qty: 0, orphan_qty: 0, day_change_val: 0 };
    const long = { ...base, tradingsymbol: 'CRUDEOIL26OCTFUT', quantity: 300, model_day_pnl: 9000 };
    const a = { ...base, tradingsymbol: 'CRUDEOIL26NOVFUT', quantity: -200, model_day_pnl: 1 };
    const b = { ...base, tradingsymbol: 'CRUDEOIL26DECFUT', quantity: -100, model_day_pnl: 2 };
    const out = splitPairedLots([long, a, b]);
    const pieces = out.filter(r => r.tradingsymbol === 'CRUDEOIL26OCTFUT');
    expect(pieces).toHaveLength(2);
    expect(pieces.reduce((s, p) => s + p.model_day_pnl, 0)).toBeCloseTo(9000, 6);
    expect(pieces.every(p => p.model_day_pnl < 9000)).toBe(true);
  });
});

describe('NavStrip / NavBreakdown aggregation across lifecycles', () => {
  const open = { tradingsymbol: 'GOLD26DEC130000PE', quantity: -100, model_day_pnl: -195318, model_day_pnl_basis: 'model' };
  const closed = { tradingsymbol: 'GOLDM26DEC124000CE', quantity: 0, model_day_pnl: 36980, model_day_pnl_basis: 'realised',
    realised: 36980, unrealised: 0 };
  const fut = { tradingsymbol: 'GOLD27FEBFUT', quantity: -100, model_day_pnl: -196500, model_day_pnl_basis: 'linear' };

  it('Model P&L = Σ open model + closed realised, no marker when every open leg resolved', () => {
    expect(sumModelDayPnl([open, closed, fut])).toBe(-195318 + 36980 - 196500);
    expect(modelDayPnlHasGap([open, closed, fut])).toBe(false);
  });

  it('an unresolved OPEN leg is summed at its actual Day P&L but flagged (marker), a closed leg never is', () => {
    const unresolved = { tradingsymbol: 'GOLDM26DEC127000PE', quantity: -40, model_day_pnl: null,
      realised: 0, unrealised: -58340 };
    expect(modelDayPnlContribution(unresolved)).toBe(baseDayPnlForPosition(unresolved));
    expect(modelDayPnlHasGap([open, closed, unresolved])).toBe(true);
    const closedNoValue = { ...closed, model_day_pnl: null };
    expect(modelDayPnlHasGap([open, closedNoValue])).toBe(false);
    expect(modelDayPnlContribution(closedNoValue)).toBeNull();
  });

  it('pure-equity book counts its actual Day P&L; only an empty book renders null (—)', () => {
    expect(sumModelDayPnl([{ tradingsymbol: 'RELIANCE', exchange: 'NSE', quantity: 10, model_day_pnl: null, unrealised: 700, prev_settlement_pnl: 200 }])).toBe(500);
    expect(sumModelDayPnl([])).toBeNull();
  });
});

describe('modelBasisTooltip labels what the figure is', () => {
  it('names realised / linear / settled / model and the missing case', () => {
    expect(modelBasisTooltip('realised', 5)).toMatch(/realised/i);
    expect(modelBasisTooltip('linear', 5)).toMatch(/future/i);
    expect(modelBasisTooltip('settled', 5)).toMatch(/expired/i);
    expect(modelBasisTooltip('model', 5)).toMatch(/model/i);
    expect(modelBasisTooltip(null, null)).toMatch(/never substituted/i);
    expect(modelBasisTooltip(null, 5)).toBeUndefined();
  });
});
