import { describe, it, expect } from 'vitest';
import { orderQtyView, orderQtyShort } from '../order/orderQty.js';
import { buildGhosts } from '../order/chaseDisplayGrace.js';

describe('orderQtyView (partial close display SSOT)', () => {
  it('fresh OPEN order shows the bare total, no 0/N', () => {
    const v = orderQtyView({ quantity: 20, status: 'OPEN', filled_quantity: 0 });
    expect(v.text).toBe('20'); expect(v.partial).toBe(false); expect(v.remaining).toBe(20);
  });
  it('partly filled close shows filled/total and remaining', () => {
    const v = orderQtyView({ quantity: 50, status: 'OPEN', filled_quantity: 30 });
    expect(v.text).toBe('30/50'); expect(v.partial).toBe(true); expect(v.remaining).toBe(20);
  });
  it('broker pending_quantity wins for a resting partly filled order', () => {
    const v = orderQtyView({ quantity: 50, status: 'OPEN', filled_quantity: 10, pending_quantity: 40 });
    expect(v.remaining).toBe(40); expect(v.text).toBe('10/50');
  });
  it('terminal FILLED without filled_quantity falls back to total', () => {
    expect(orderQtyView({ quantity: 20, status: 'FILLED' }).text).toBe('20/20');
    expect(orderQtyView({ quantity: 20, status: 'OPEN', fill_price: 5 }).text).toBe('20/20');
  });
  it('cancelled after partial fill keeps progress; short qty text', () => {
    expect(orderQtyView({ quantity: 50, status: 'CANCELLED', filled_quantity: 30 }).text).toBe('30/50');
    expect(orderQtyShort({ quantity: 50, status: 'CANCELLED', filled_quantity: 30 })).toBe('30/50');
    expect(orderQtyShort({ quantity: 50, status: 'OPEN' })).toBe('50');
  });
  it('sign is ignored and lots derive from contracts / lot size', () => {
    const v = orderQtyView({ quantity: -20, status: 'OPEN' }, { lotSize: 10 });
    expect(v.total).toBe(20); expect(v.lots).toBe(2); expect(v.lotsText).toBe('2 lots');
    expect(orderQtyView({ quantity: 10 }, { lotSize: 10 }).lotsText).toBe('1 lot');
    expect(orderQtyView({ quantity: 15 }, { lotSize: 10 }).lots).toBe(null);
    expect(orderQtyView({ quantity: 20 }, { lotSize: 1 }).lots).toBe(null);
  });
  it('ghost rows keep filled_quantity of the finished chase', () => {
    const g = buildGhosts([{ id: 1, account: 'A', transaction_type: 'SELL', quantity: 50, symbol: 'X' }],
      [{ id: 1, status: 'CANCELLED', filled_quantity: 30 }], 0, 1000);
    expect(g[0].filled_quantity).toBe(30);
    expect(orderQtyView(g[0]).text).toBe('30/50');
  });
});
