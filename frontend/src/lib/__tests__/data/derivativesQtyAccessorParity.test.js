import { describe, it, expect } from 'vitest';
import { legDisplayQty, legPnlDisplay } from '$lib/data/derivativesMath.js';
// @ts-ignore
import pageSrc from '../../../routes/(algo)/admin/derivatives/+page.svelte?raw';

// A closed F&O piece (broker qty 0) carrying the ACTUAL closed contracts.
const closed = {
  symbol: 'NIFTY26DEC25000CE', kind: 'opt', qty: 0, _closedQty: 150, lots: 5, lot_size: 75,
  pnl: 1200, realised: 1200,
};

describe('Legs Qty sort/export accessor agrees with the cell for a closed piece', () => {
  it('legDisplayQty returns the real closed contracts (not 0)', () => {
    expect(legDisplayQty(closed)).toBe(150);
  });
  it('page sort accessors read legDisplayQty directly, with no closed->0 override', () => {
    expect(pageSrc).toMatch(/qty: \{ type: 'number', accessor: \(c\) => legDisplayQty\(c\) \}/);
    expect(pageSrc).not.toMatch(/legIsClosed\(c\) \? 0 : legDisplayQty\(c\)/);
  });
  it('pnl accessor chain gets the same qty the cell passes (legPnlDisplay is qty-insensitive when row pnl is set)', () => {
    const q = legDisplayQty(closed);
    expect(legPnlDisplay(closed, 10, 8, q, false, false)).toBe(1200);
  });
});
