// Exhaustive lifecycle matrix (2026-12-16 operator follow-up) — frontend half.
// Same independent FIFO ledger as backend/tests/test_pnl_lifecycle_matrix_2026_12_16.py:
// overnight {long, short, none} x lifecycle x {option, future, equity}.
// Invariants: Day P&L == realised_today + unrealised remainder (FIFO truth);
// new position: lifetime == Day; sum of split pieces == the row (Day, lifetime,
// model); model of a closed piece is its realised amount; Pulse/Legs/NavStrip
// aggregators agree on one number.
import { describe, it, expect } from 'vitest';
import { buildPositionRowFromBroker, splitClosedReopened } from '../../data/expiryPnl.js';
import { splitPairedLots } from '../../data/lotPairSplit.js';
import { baseDayPnlForPosition, sumModelDayPnl, isOpenedToday, modelDayPnlHasGap } from '../../data/nav.js';
import { mergePositionRows } from '../../data/pulseUnified.js';

const A0 = 100, PC = 110, LTP = 120;
const LIFECYCLES = {
  unchanged: [],
  partial_close: [['S', 4, 125]],
  full_close: [['S', 10, 125]],
  close_reopen_same: [['S', 10, 125], ['B', 6, 118]],
  flip: [['S', 15, 125]],
  add_to: [['B', 5, 115]],
  partial_close_then_add: [['S', 4, 125], ['B', 3, 117]],
  multi_partial_close: [['S', 3, 125], ['S', 2, 127]],
  close_reopen_diff_px: [['S', 10, 125], ['B', 6, 112], ['S', 6, 121], ['B', 2, 119]],
  several_fills: [['B', 2, 113], ['B', 3, 116], ['S', 4, 124]],
};

function ledger(oq, fills) {
  const lots = [];
  if (oq) lots.push({ q: oq, day: PC, life: A0, o: 'c' });
  let rd = 0, rl = 0, rdC = 0;
  let bq = 0, sq = 0, bv = 0, sv = 0;
  for (const [s, n, px] of fills) {
    const sgn = s === 'B' ? 1 : -1;
    if (sgn > 0) { bq += n; bv += n * px; } else { sq += n; sv += n * px; }
    let rem = sgn * n;
    while (rem && lots.length && lots[0].q * rem < 0) {
      const lot = lots[0];
      const held = lot.q > 0 ? 1 : -1;
      const k = Math.min(Math.abs(rem), Math.abs(lot.q));
      rd += held * k * (px - lot.day); rl += held * k * (px - lot.life);
      if (lot.o === 'c') rdC += held * k * (px - lot.day);
      lot.q -= held * k; rem += held * k;
      if (lot.q === 0) lots.shift();
    }
    if (rem) lots.push({ q: rem, day: px, life: px, o: 't' });
  }
  const qty = lots.reduce((a, l) => a + l.q, 0);
  const unDay = lots.reduce((a, l) => a + l.q * (LTP - l.day), 0);
  const unLife = lots.reduce((a, l) => a + l.q * (LTP - l.life), 0);
  const avg = qty ? lots.reduce((a, l) => a + l.q * l.life, 0) / qty : 0;
  return { oq, qty, lots, rd, rl, rdC, day: rd + unDay, life: rl + unLife, avg,
    psp: oq ? oq * (PC - A0) : null, bq, sq, bv, sv };
}

function fillsFor(name, book) {
  return LIFECYCLES[name].map(([s, n, px]) => [book > 0 ? s : (s === 'B' ? 'S' : 'B'), n, px]);
}

function rawRow(sym, L, extra = {}) {
  return buildPositionRowFromBroker({
    account: 'T#####1', tradingsymbol: sym, exchange: sym === 'RELIANCE' ? 'NSE' : 'MCX', product: 'NRML',
    quantity: L.qty, average_price: L.avg, last_price: LTP, prev_close: PC,
    pnl: L.life, realised: 0, unrealised: L.life, prev_settlement_pnl: L.psp,
    overnight_quantity: L.oq, day_buy_quantity: L.bq, day_sell_quantity: L.sq,
    day_buy_value: L.bv, day_sell_value: L.sv, ...extra,
  }, 'live');
}

const CELLS = [];
for (const oq of [10, -10, 0]) for (const lc of Object.keys(LIFECYCLES)) CELLS.push([oq, lc]);
const mk = (oq, lc) => ledger(oq, fillsFor(lc, oq >= 0 ? 1 : -1));
const SYMS = { option: 'GOLD26DEC130000PE', future: 'GOLD27FEBFUT', equity: 'RELIANCE' };

describe.each(CELLS)('overnight %i / %s', (/** @type {any} */ oq, /** @type {any} */ lc) => {
  const L = mk(oq, lc);

  it.each(Object.entries(SYMS))('%s: Day P&L (baseline-diff SSOT) == FIFO realised + unrealised remainder', (_k, sym) => {
    expect(baseDayPnlForPosition(rawRow(sym, L))).toBeCloseTo(L.day, 6);
  });

  it('lifetime P&L == Day P&L for a position with no overnight qty', () => {
    if (oq !== 0) return;
    const r = rawRow(SYMS.option, L);
    expect(isOpenedToday(r)).toBe(true);
    expect(baseDayPnlForPosition(r)).toBeCloseTo(L.life, 6);
  });

  it('a carried position is never "opened today"', () => {
    if (oq === 0) return;
    expect(isOpenedToday(rawRow(SYMS.option, L))).toBe(false);
  });

  it('split pieces sum to the row: Day P&L, lifetime P&L and model', () => {
    const target = L.qty === 0 ? L.day : L.day + 7;   // a flat row's model IS its realised day P&L
    const row = rawRow(SYMS.option, L, { model_day_pnl: target, model_day_pnl_basis: 'model' });
    const pieces = splitClosedReopened(row);
    const sum = (f) => pieces.reduce((a, p) => a + f(p), 0);
    expect(sum(baseDayPnlForPosition)).toBeCloseTo(L.day, 6);
    expect(sum((p) => Number(p.pnl))).toBeCloseTo(L.life, 6);
    expect(sum((p) => p.model_day_pnl ?? 0)).toBeCloseTo(target, 6);
    // lot-pairing split keeps the same invariant
    const lotted = splitPairedLots(pieces.map((p) => ({ ...p, quantity: p.qty })));
    expect(lotted.reduce((a, p) => a + (p.model_day_pnl ?? 0), 0)).toBeCloseTo(target, 6);
  });

  it('closed piece: model == its Day P&L (realised, final), basis realised', () => {
    const pieces = splitClosedReopened(rawRow(SYMS.option, L, { model_day_pnl: L.day, model_day_pnl_basis: 'model' }));
    for (const p of pieces.filter((x) => x._splitTag === 'closed')) {
      expect(p.model_day_pnl).toBeCloseTo(baseDayPnlForPosition(p), 6);
      expect(p.model_day_pnl_basis).toBe('realised');
    }
  });

  it('closed piece of an OVERNIGHT close equals the FIFO realised on the carried lots (single-price cells)', () => {
    const pieces = splitClosedReopened(rawRow(SYMS.option, L));
    const closed = pieces.find((x) => x._splitTag === 'closed');
    if (!closed || oq === 0) return;
    // multi-price intraday cells average the exit/entry (the frontend has no per-fill data);
    // the carried-lot realised is exact whenever the closing fills share one price.
    const closing = LIFECYCLES[lc].filter(([s]) => (oq > 0 ? s === 'S' : s === 'B'));
    const px = new Set(closing.map(([, , p]) => p));
    if (px.size > 1 || lc.includes('reopen_diff') || lc === 'flip') return;
    expect(baseDayPnlForPosition(closed)).toBeCloseTo(L.rdC, 6);
  });

  it('Pulse merged row: Day P&L and lifetime P&L agree for an opened-today position even on a live tick', () => {
    if (oq !== 0) return;
    const byKey = {};
    const row = rawRow(SYMS.option, L);
    const pos = [{ ...row, tradingsymbol: row.symbol, quantity: row.qty, average_price: row.avg_cost,
      last_price: row.ltp, prev_close: PC, pnl: row.pnl, realised: 0, unrealised: row.pnl,
      prev_settlement_pnl: null, overnight_quantity: 0 }];
    mergePositionRows(byKey, pos, true, {}, {
      snapOf: () => ({ ltp: LTP + 5 }), getInst: null, baseDayPnlForPosition,
    });
    const out = Object.values(byKey)[0];
    expect(out.pnl).toBeCloseTo(out.day_pnl, 6);
  });
});

describe('Model aggregates across the matrix', () => {
  it('flat F&O rows carry their realised value and never raise a gap; open unresolved rows do', () => {
    for (const [oq, lc] of CELLS) {
      const L = mk(oq, lc);
      const flat = { tradingsymbol: SYMS.option, quantity: L.qty, model_day_pnl: L.qty === 0 ? L.rd : null, realised: 0 };
      if (L.qty === 0) {
        expect(modelDayPnlHasGap([flat])).toBe(false);
        expect(sumModelDayPnl([flat])).toBeCloseTo(L.rd, 6);
      } else {
        expect(modelDayPnlHasGap([flat])).toBe(true);
      }
    }
  });
});
