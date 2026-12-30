// #187 P2 — one per-row selector for the book. Every surface's row builder must
// equal it. Fixture: two accounts on one contract, a short option, a position
// opened today, a stale-baseline row, and one stock held in two accounts.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import {
  lifetimePnl, selectPosition, selectHolding, selectPositions, selectHoldings,
  sumRows, totalsBy, holdingRowValue, gridPositionRow, gridHoldingRow, summaryRows, moverRows, liveRowPnl,
} from '$lib/data/bookRows.js';
import { isOpenedToday, baseDayPnlForPosition, positionPrevMv, holdingDayPnl } from '$lib/data/nav.js';
import { positionsTotalsRow, holdingsTotalsRow } from '$lib/data/positionsTotals.js';
import { mergePositionRows, mergeHoldingRows } from '$lib/data/pulseUnified.js';
import { rollupByUnderlying } from '$lib/data/derivativesMath.js';
import { buildPagePositionRows, buildPageHoldingRows, sameLegs } from '$lib/derivatives/pageLoad.js';
import { splitPairedLots } from '$lib/data/lotPairSplit.js';

// The session gate is the only clock dependency: open unless a case closes it.
const closed = vi.hoisted(() => new Set());
vi.mock('$lib/marketHours.js', async (orig) => ({
  .../** @type {any} */ (await orig()),
  // Like the real gate, an empty exchange is closed.
  segmentOpenForExchange: (/** @type {string} */ exch) => !!exch && !closed.has(exch),
}));
beforeEach(() => closed.clear());

const pos = (o) => ({
  account: 'AA1', tradingsymbol: 'NIFTY26DEC24000CE', exchange: 'NFO', product: 'NRML',
  quantity: 50, overnight_quantity: 50, average_price: 100, prev_close: 110, last_price: 120,
  pnl: 1000, realised: 0, unrealised: 1000, day_change_val: 500, prev_settlement_pnl: 500, ...o,
});
const POS = [
  pos({}),
  pos({ account: 'BB2', quantity: 100, overnight_quantity: 100, average_price: 105, pnl: 1500, unrealised: 1500, day_change_val: 1000 }),
  pos({ tradingsymbol: 'NIFTY26DEC23000PE', quantity: -50, overnight_quantity: -50, average_price: 80, prev_close: 70, last_price: 60 }),
  pos({ account: 'BB2', tradingsymbol: 'BANKNIFTY26DEC50000CE', quantity: 30, overnight_quantity: 0, average_price: 200, prev_close: 0, last_price: 210, pnl: 300, unrealised: 300, prev_settlement_pnl: null, day_change_val: 300 }),
  pos({ tradingsymbol: 'NIFTY26DEC25000CE', average_price: 30, prev_close: 40, last_price: 48, pnl: 900, unrealised: 900, baseline_stale: true, prev_settlement_pnl: null, day_change_val: 0 }),
];
const hold = (o) => ({
  account: 'AA1', tradingsymbol: 'INFY', exchange: 'NSE', quantity: 10, opening_quantity: 25,
  average_price: 1500, prev_close: 1490, close_price: 1490, last_price: 1500,
  pnl: 0, day_change_val: 100, inv_val: 15000, cur_val: 15000, ...o,
});
const HOLD = [hold({}), hold({ account: 'BB2', quantity: 4, average_price: 1400, pnl: 400, inv_val: 5600, cur_val: 6000, day_change_val: 40 })];

const TICK = {
  NIFTY26DEC24000CE: 121, NIFTY26DEC23000PE: 58, BANKNIFTY26DEC50000CE: 215,
  NIFTY26DEC25000CE: 49, INFY: 1510,
};
const tickOf = (s) => TICK[s] ?? null;
const snapOf = (s) => (TICK[s] ? { ltp: TICK[s], ltp_ts: 1 } : null);
const sel = selectPositions(POS, tickOf);
const selH = selectHoldings(HOLD, tickOf);
const sum = (list, f) => list.reduce((s, r) => s + f(r), 0);

describe('selector', () => {
  it('lifetime P&L is tick-live: 1000 at 120 becomes 1050 at 121', () => {
    expect(sel[0]._live_pnl).toBe(1050);
    expect(sel[0]._live_ltp).toBe(121);
    expect(sel[2]._live_pnl).toBe(1100); // short: -50 x (58 - 60)
  });
  it('a position opened today keeps the polled figure, equal to its day P&L', () => {
    expect(isOpenedToday(POS[3])).toBe(true);
    expect(sel[3]._live_pnl).toBe(300);
    expect(sel[3]._day_pnl).toBe(300);
  });
  it('day P&L and previous value are the nav.js formulas, stale baseline included', () => {
    for (let i = 0; i < POS.length; i++) {
      expect(sel[i]._day_pnl).toBe(baseDayPnlForPosition(POS[i]));
      expect(sel[i]._prev_mv).toBe(positionPrevMv(POS[i]));
    }
  });
  it('a flat row carried from yesterday keeps prev_close x |overnight qty|', () => {
    expect(positionPrevMv(pos({ quantity: 0, overnight_quantity: -50 }))).toBe(5500);
  });
  it('holding day P&L, lifetime and value share one LTP and use quantity, never opening_quantity', () => {
    const h = selH[0];
    expect(h._day_pnl).toBe(holdingDayPnl(HOLD[0]) + (1510 - 1500) * 10); // 100 + 100
    expect(h._live_pnl).toBe((1510 - 1500) * 10);
    expect(h._cur_val).toBe(15100);
    expect(h._qty).toBe(10);
    expect(h._prev_mv).toBe(14900);
  });
  it('holding day P&L is (tick - prev_close) x qty, whatever the polled price', () => {
    const flatPoll = hold({ prev_close: 2850, last_price: 2850.001, day_change_val: 350 });
    expect(selectHolding(flatPoll, 2900)._day_pnl).toBeCloseTo(500, 9);
    expect(selectHolding(hold({ prev_close: 100, last_price: 0, day_change_val: 7 }), 106)._day_pnl).toBe(60);
    expect(selectHolding(hold({ prev_close: 100, last_price: 105, day_change_val: 50 }), 100)._day_pnl).toBe(0);
    // post-settlement: both on prev_close, the broker figure stands
    expect(selectHolding(hold({ prev_close: 100, last_price: 100, day_change_val: 7 }), 100)._day_pnl).toBe(7);
  });
  it('no tick: the polled figures, unchanged', () => {
    expect(selectPosition(POS[0])._live_pnl).toBe(1000);
    expect(selectHolding(HOLD[0])._day_pnl).toBe(holdingDayPnl(HOLD[0]));
    expect(lifetimePnl({ pnl: 7, quantity: 0 }, 500)).toBe(7);
  });
});

describe('totals', () => {
  it('empty or missing books give empty results, never NaN', () => {
    for (const none of [null, undefined, []]) {
      expect(selectPositions(none)).toEqual([]);
      expect(sumRows(none)).toMatchObject({ day_pnl: 0, pnl: 0, prev_mv: 0, dayPct: null, count: 0 });
      expect(totalsBy(none)).toEqual({});
    }
  });
  it('by account and by any filter are sums of the same rows', () => {
    const by = totalsBy(sel);
    expect(by.AA1.pnl).toBe(sum(sel.filter((r) => r.account === 'AA1'), (r) => r._live_pnl));
    expect(by.AA1.day_pnl + by.BB2.day_pnl).toBeCloseTo(sumRows(sel).day_pnl, 9);
    const nifty = sumRows(sel, (r) => r.tradingsymbol.startsWith('NIFTY'));
    expect(nifty.count).toBe(4);
    expect(nifty.pnl).toBe(sum([sel[0], sel[1], sel[2], sel[4]], (r) => r._live_pnl));
  });
});

describe('parity: every surface row equals the selector', () => {
  it('Performance / grid rows', () => {
    for (const r of sel) {
      expect(gridPositionRow(r)).toMatchObject({
        pnl: r._live_pnl, day_change_val: r._day_pnl, day_change_percentage: r._day_pct,
        last_price: r._live_ltp, pnl_percentage: r._pnl_pct,
      });
    }
    for (const r of selH) {
      expect(gridHoldingRow(r)).toMatchObject({
        pnl: r._live_pnl, day_change_val: r._day_pnl, cur_val: r._cur_val, inv_val: r._inv_val,
      });
    }
  });

  it('Pulse positions rows', () => {
    for (let i = 0; i < POS.length; i++) {
      const byKey = {};
      mergePositionRows(byKey, [POS[i]], true, {}, { snapOf, getInst: null });
      const row = Object.values(byKey)[0];
      expect(row.day_pnl).toBeCloseTo(sel[i]._day_pnl, 9);
      expect(row.pnl).toBeCloseTo(sel[i]._live_pnl, 9);
    }
  });

  it('Pulse holdings rows', () => {
    for (let i = 0; i < HOLD.length; i++) {
      const byKey = {};
      mergeHoldingRows(byKey, [HOLD[i]], true, {}, { snapOf, getInst: null, isMarketOpen: () => true });
      const row = Object.values(byKey)[0];
      expect(row.day_pnl).toBeCloseTo(selH[i]._day_pnl, 9);
      expect(row.pnl).toBeCloseTo(selH[i]._live_pnl, 9);
    }
  });

  it('summary grids and TOTAL rows (Pulse, Performance, dashboard, NavStrip)', () => {
    const { body, total } = summaryRows(sel.map(gridPositionRow));
    const by = totalsBy(sel);
    for (const r of body) {
      expect(r.pnl).toBe(by[r.account].pnl);
      expect(r.day_pnl).toBe(by[r.account].day_pnl);
    }
    const t = positionsTotalsRow(sel.map(gridPositionRow));
    expect(t.pnl).toBeCloseTo(total[0].pnl, 9);
    expect(t.day_change_val).toBeCloseTo(total[0].day_pnl, 9);
    const th = holdingsTotalsRow(selH.map(gridHoldingRow));
    expect(th.pnl).toBeCloseTo(sumRows(selH).pnl, 9);
    expect(th.day_change_val).toBeCloseTo(sumRows(selH).day_pnl, 9);
  });

  it('winners / losers rank positions and holdings by day P&L, one row per symbol', () => {
    const movers = moverRows([...selH, ...sel]);
    const c = movers.find((m) => m.symbol === 'NIFTY26DEC24000CE');
    expect(c.pnl).toBe(sel[0]._day_pnl + sel[1]._day_pnl);
    expect(c.pnl).not.toBe(sel[0]._live_pnl + sel[1]._live_pnl);
    expect(movers.find((m) => m.symbol === 'INFY').pnl).toBe(selH[0]._day_pnl + selH[1]._day_pnl);
  });

  it('derivatives legs and by-underlying rollup', () => {
    const legs = POS.map((p) => ({
      ...p, source: 'live', symbol: p.tradingsymbol, qty: p.quantity,
      ltp: p.last_price, avg_cost: p.average_price, _openedToday: isOpenedToday(p),
    }));
    const pnlOf = (c) => liveRowPnl(c, tickOf(c.symbol));
    legs.forEach((c, i) => expect(pnlOf(c)).toBe(sel[i]._live_pnl));
    const groups = rollupByUnderlying({
      positions: legs, holdings: [], wantedSource: 'live',
      matchAccount: () => true, matchStrategy: () => true, filterQ: '',
      decomposeSymbol: (s) => ({ root: /^[A-Z]+/.exec(s)[0] }),
      targetsForProxy: () => [], getOptionUnderlyingLot: () => 0,
      baseDayPnlForPosition, pnlOf,
    });
    const nifty = groups.find((g) => g.underlying === 'NIFTY');
    const want = sumRows(sel, (r) => r.tradingsymbol.startsWith('NIFTY'));
    expect(nifty.pnl_without).toBe(want.pnl);
    expect(nifty.day_without).toBe(want.day_pnl);
  });

  it('sim, draft, equity and provisional legs never take the tick', () => {
    for (const extra of [{ source: 'sim' }, { source: 'live', kind: 'eq' }, { source: 'live', _provisional: true }]) {
      expect(liveRowPnl({ pnl: 5, qty: 10, ltp: 1, ...extra }, 100)).toBe(5);
    }
  });
});

const rollup = (positions, holdings = [], lot = 0) => rollupByUnderlying({
  positions, holdings, wantedSource: 'live',
  matchAccount: () => true, matchStrategy: () => true, filterQ: '',
  decomposeSymbol: (s) => ({ root: /^[A-Z]+/.exec(s)[0] }),
  targetsForProxy: () => [], getOptionUnderlyingLot: () => lot,
  baseDayPnlForPosition, pnlOf: (c) => liveRowPnl(c, tickOf(c.symbol)),
});

describe('parity through the real page builders, split rows included', () => {
  // Carried 50, sold 20 and re-bought 30 today.
  const reopened = pos({
    quantity: 60, day_sell_quantity: 20, day_sell_value: 2300, day_buy_quantity: 30, day_buy_value: 3450,
    pnl: 1100, unrealised: 1100,
  });
  const parent = selectPosition(reopened, tickOf(reopened.tradingsymbol));

  it('derivatives: closed/reopened pieces sum to the parent selector figure', () => {
    const rows = buildPagePositionRows([reopened]);
    expect(rows.length).toBeGreaterThan(1);
    expect(sum(rows, (c) => liveRowPnl(c, tickOf(c.symbol)))).toBeCloseTo(parent._live_pnl, 6);
  });

  it('derivatives: the whole fixture book through buildPagePositionRows', () => {
    const rows = buildPagePositionRows(POS);
    expect(sum(rows, (c) => liveRowPnl(c, tickOf(c.symbol)))).toBeCloseTo(sumRows(sel).pnl, 6);
    const nifty = rollup(rows).find((g) => g.underlying === 'NIFTY');
    const want = sumRows(sel, (r) => r.tradingsymbol.startsWith('NIFTY'));
    expect(nifty.pnl_without).toBeCloseTo(want.pnl, 6);
  });

  it('Pulse: lot-paired pieces sum to the parent selector figure', () => {
    const short = pos({ tradingsymbol: 'NIFTY26DEC25500CE', quantity: -20, overnight_quantity: -20, average_price: 50, last_price: 40, pnl: 200, unrealised: 200 });
    const book = [POS[0], short];
    const pieces = splitPairedLots(book);
    expect(pieces.length).toBeGreaterThan(book.length);
    const want = sumRows(selectPositions(book, tickOf));
    const got = sumRows(selectPositions(pieces, tickOf));
    expect(got.pnl).toBeCloseTo(want.pnl, 6);
    expect(got.day_pnl).toBeCloseTo(want.day_pnl, 6);
  });

  it('derivatives equity rows: selector figures, remaining quantity only', () => {
    const rows = buildPageHoldingRows(selH.map((h) => ({ ...h, _day_pnl: h._day_pnl })));
    expect(sum(rows, (r) => r.pnl)).toBeCloseTo(sumRows(selH).pnl, 9);
    const g = rollup(buildPagePositionRows([pos({ tradingsymbol: 'INFY26DECFUT' })]), rows, 400).find((x) => x.underlying === 'INFY');
    expect(g.qty_eq).toBe(14); // 10 + 4 held, not the 25 opening
    expect(g.day_with - g.day_without).toBeCloseTo(sumRows(selH).day_pnl, 9);
  });
});

describe('sameLegs: a tick on a held stock does not re-publish the strategy legs', () => {
  const eq = { kind: 'eq', symbol: 'INFY', qty: 10, avg_cost: 1500, source: 'live', ltp: 1500, pnl: 0 };
  const opt = { kind: 'opt', symbol: 'X', qty: 50, avg_cost: 1, source: 'live', ltp: 2, pnl: 3 };
  it('ignores equity price fields only', () => {
    expect(sameLegs([eq, opt], [{ ...eq, ltp: 1510, pnl: 100 }, opt])).toBe(true);
    expect(sameLegs([eq, opt], [{ ...eq, qty: 9 }, opt])).toBe(false);
    expect(sameLegs([eq, opt], [eq, { ...opt, ltp: 4 }])).toBe(false);
    expect(sameLegs([eq], [eq, opt])).toBe(false);
  });
});

describe('closed exchange: a leftover tick never moves the settled row', () => {
  const settled = hold({ prev_close: 110, last_price: 110, average_price: 100, day_change_val: 500, pnl: 100 });

  it('holding keeps the settled day figure, lifetime and value', () => {
    closed.add('NSE');
    const s = selectHolding(settled, 109.5);
    expect(s._day_pnl).toBe(500);
    expect(s._live_ltp).toBe(110);
    expect(s._live_pnl).toBe(100);
    expect(s._cur_val).toBe(1100);
  });

  it('holding after the close: (settlement - prev_close) x qty, not the tick', () => {
    closed.add('NSE');
    expect(selectHolding(hold({}), 1510)._day_pnl).toBe(100);
  });

  it('position lifetime and the derivatives row stay on the polled figure', () => {
    closed.add('NFO');
    expect(selectPosition(pos({}), 121)._live_pnl).toBe(1000);
    expect(selectPosition(pos({}), 121)._live_ltp).toBe(120);
    expect(liveRowPnl({ source: 'live', exchange: 'NFO', qty: 50, ltp: 120, pnl: 1000 }, 121)).toBe(1000);
  });

  it('the gate is per row: MCX ticks while NSE is closed', () => {
    closed.add('NSE');
    expect(selectPosition(pos({ exchange: 'MCX' }), 121)._live_pnl).toBe(1050);
    expect(selectHolding(hold({}), 1510)._live_ltp).toBe(1500);
  });

  it('a holding with no exchange is gated as NSE', () => {
    closed.add('NSE');
    expect(selectHolding(hold({ exchange: undefined }), 1510)._live_ltp).toBe(1500);
  });

  it('Pulse merge rows go through the same gate', () => {
    closed.add('NSE');
    const byKey = {};
    mergeHoldingRows(byKey, [settled], true, {}, { snapOf: () => ({ ltp: 109.5, ltp_ts: 1 }), getInst: () => null, isMarketOpen: () => false });
    expect(Object.values(byKey)[0].day_pnl).toBe(500);
  });
});

describe('sameLegs: an expired F&O leg still republishes', () => {
  it('pnl or realised changes are seen', () => {
    const leg = { symbol: 'NIFTY25DEC24000CE', kind: 'ce', qty: 0, pnl: 100, realised: 100, _expired: true };
    expect(sameLegs([leg], [{ ...leg }])).toBe(true);
    expect(sameLegs([leg], [{ ...leg, pnl: 101 }])).toBe(false);
    expect(sameLegs([leg], [{ ...leg, realised: 90 }])).toBe(false);
  });
});

describe('rows keep their exchange through the builders, so they still tick', () => {
  it('a derivatives leg built from a book row goes 1000 to 1050', () => {
    const [leg] = buildPagePositionRows([pos({})]);
    expect(leg.exchange).toBe('NFO');
    expect(liveRowPnl(leg, 121)).toBe(1050);
    for (const piece of splitPairedLots([{ ...leg }])) expect(piece.exchange).toBe('NFO');
  });
});

describe('Pulse holdings value uses the same gate', () => {
  const row = { exchange: 'NSE', qty_hold: 10, _cur_val_fallback: 1100 };
  it('open: LTP x shares; closed or no LTP: the settled value', () => {
    expect(holdingRowValue(row, 109.5)).toBe(1095);
    expect(holdingRowValue(row, 0)).toBe(1100);
    closed.add('NSE');
    expect(holdingRowValue(row, 109.5)).toBe(1100);
  });
});

