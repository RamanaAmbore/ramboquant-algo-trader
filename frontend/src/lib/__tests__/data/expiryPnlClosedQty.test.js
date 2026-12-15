/**
 * splitClosedReopened stamps the ACTUAL closed size on the closed piece
 * (PLAN A3 item 14) — the same quantity its own P&L is sized on — and gives
 * the closed piece its own overnight_quantity.
 */
import { describe, it, expect, vi } from 'vitest';

vi.mock('$lib/data/instruments', () => ({ getInstrument: vi.fn(), getOptionUnderlyingLot: vi.fn(), hasFNO: vi.fn() }));

import { splitClosedReopened, buildPositionRowFromBroker } from '$lib/data/expiryPnl.js';
import { closedLotsFor } from '$lib/data/closedQty.js';

const LOT = 75;
function row(o) {
  return buildPositionRowFromBroker({
    tradingsymbol: 'NIFTY26DEC25000CE', account: 'ZG0790', exchange: 'NFO',
    average_price: 100, last_price: 90, prev_close: 95, lot_size: LOT, ...o,
  }, 'live');
}

describe('splitClosedReopened — closed piece carries the actual closed size', () => {
  it('partial close of an overnight long: closed 1 lot + open 1 lot == 2 lots carried', () => {
    const p = row({ quantity: 75, overnight_quantity: 150, day_sell_quantity: 75, day_sell_value: 75 * 95, pnl: 0 });
    const [closed, open] = splitClosedReopened(p);
    expect(closed._closedQty).toBe(75);
    expect(closedLotsFor(closed, null)).toBe(1);
    expect(open.qty / LOT).toBe(1);
    expect(closedLotsFor(closed, null) + open.qty / LOT).toBe(150 / LOT);
    // own O/N qty on the closed piece; open sibling keeps the carry (nav.js reads it)
    expect(closed.overnight_quantity).toBe(75);
    expect(open.overnight_quantity).toBe(150);
  });

  it('flip: long 150 overnight, sold 225 -> closed piece shows 2 lots (the overnight portion its P&L covers)', () => {
    const p = row({ quantity: -75, overnight_quantity: 150, day_sell_quantity: 225, day_sell_value: 225 * 95, pnl: -100 });
    const [closed] = splitClosedReopened(p);
    expect(closed._closedQty).toBe(150);
    expect(closedLotsFor(closed, null)).toBe(2);
  });

  it('intraday round trip + still open: closed piece = min(dbq,dsq), O/N 0', () => {
    const p = row({ quantity: 75, overnight_quantity: 0, day_buy_quantity: 150, day_sell_quantity: 75,
      day_buy_value: 150 * 100, day_sell_value: 75 * 110, pnl: 10 });
    const [closed, open] = splitClosedReopened(p);
    expect(closed._closedQty).toBe(75);
    expect(closed.overnight_quantity).toBe(0);
    expect(open._closedQty).toBeUndefined();
  });

  it('fully closed overnight long: whole-position matched volume, single piece', () => {
    const p = row({ quantity: 0, overnight_quantity: 150, day_sell_quantity: 150, day_sell_value: 150 * 95, pnl: -500, lots: 5 });
    const pieces = splitClosedReopened(p);
    expect(pieces).toHaveLength(1);
    expect(pieces[0]._closedQty).toBe(150);
    expect(closedLotsFor(pieces[0], null)).toBe(2); // not the backend whole-life 5
  });

  it('fully closed intraday round trip', () => {
    const p = row({ quantity: 0, overnight_quantity: 0, day_buy_quantity: 75, day_sell_quantity: 75,
      day_buy_value: 75 * 100, day_sell_value: 75 * 110, pnl: 750 });
    const [c] = splitClosedReopened(p);
    expect(c._closedQty).toBe(75);
  });

  it('Groww hidden-overnight (oq=0, sells only): unsplit/unstamped -> backend lots fallback', () => {
    const p = row({ quantity: 0, overnight_quantity: 0, day_sell_quantity: 225, lots: 3 });
    const pieces = splitClosedReopened(p);
    expect(pieces[0]._closedQty).toBeUndefined();
    expect(closedLotsFor(pieces[0], null)).toBe(3);
  });
});
