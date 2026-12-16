import { describe, it, expect } from 'vitest';
import { lotsFromContracts, isOffLotQty, resolveCloseSeed } from '../order/lotQty.js';

const rows = [
  { account: 'ZG1', tradingsymbol: 'GOLDM26DECFUT', product: 'NRML', quantity: -20 },
  { account: 'ZG1', tradingsymbol: 'GOLDM26DECFUT', product: 'MIS', quantity: -10 },
  { account: 'ZG2', tradingsymbol: 'GOLDM26DECFUT', product: 'NRML', quantity: -50 },
];
describe('lotsFromContracts / isOffLotQty', () => {
  it('floors, min 1, never seeds more than held', () => {
    expect(lotsFromContracts(15, 10)).toBe(1);
    expect(lotsFromContracts(29, 10)).toBe(2);
    expect(lotsFromContracts(-30, 10)).toBe(3);
    expect(lotsFromContracts(5, 10)).toBe(1);
    expect(lotsFromContracts(20, 0)).toBe(1);
  });
  it('flags off-lot quantities', () => {
    expect(isOffLotQty(15, 10)).toBe(true);
    expect(isOffLotQty(20, 10)).toBe(false);
    expect(isOffLotQty(15, 1)).toBe(false);
  });
});
describe('resolveCloseSeed', () => {
  it('seeds exactly one account + product leg, not the merged total', () => {
    const s = resolveCloseSeed({ symbol: 'goldm26decfut', account: 'ZG1', product: 'MIS', signedQty: -30, positionRows: rows });
    expect(s).toMatchObject({ qty: 10, currentQty: -10, product: 'MIS', ambiguous: false });
  });
  it('mixed products without a product picks the largest leg and flags ambiguity', () => {
    const s = resolveCloseSeed({ symbol: 'GOLDM26DECFUT', account: 'ZG1', signedQty: -30, positionRows: rows });
    expect(s).toMatchObject({ qty: 20, currentQty: -20, product: 'NRML', ambiguous: true });
  });
  it('never mixes in another account', () => {
    const s = resolveCloseSeed({ symbol: 'GOLDM26DECFUT', account: 'ZG2', signedQty: -80, positionRows: rows });
    expect(s.qty).toBe(50);
  });
  it('falls back to the host qty when the book has no matching leg', () => {
    const s = resolveCloseSeed({ symbol: 'X', account: 'ZG1', product: 'CNC', signedQty: 7, positionRows: rows });
    expect(s).toMatchObject({ qty: 7, currentQty: 7, product: 'CNC' });
  });
});
