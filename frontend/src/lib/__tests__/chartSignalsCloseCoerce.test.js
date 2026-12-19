import { describe, it, expect } from 'vitest';
import { vwapSignals, bollingerSignals } from '$lib/chart/indicators.js';

// Both signal fns share one close coercer: number | {close} | junk -> number | null.
describe('signal close coercion (shared cv helper)', () => {
  it('vwapSignals accepts bare numbers and bar objects alike', () => {
    const vw = [10, 10, 10];
    const nums = vwapSignals([9, 9, 11], vw);
    const bars = vwapSignals([{ close: 9 }, { close: 9 }, { close: 11 }], vw);
    expect(nums).toEqual([{ i: 2, type: 'buy' }]);
    expect(bars).toEqual(nums);
  });
  it('vwapSignals skips non-finite closes', () => {
    expect(vwapSignals([9, NaN, 11], [10, 10, 10])).toEqual([]);
  });
  it('bollingerSignals tolerates bar objects and null closes without throwing', () => {
    const bb = [{ upper: 12, lower: 8 }, { upper: 12, lower: 8 }, { upper: 12, lower: 8 }];
    expect(() => bollingerSignals([{ close: 7 }, null, { close: 13 }], bb)).not.toThrow();
    expect(bollingerSignals([7, 10, 10], bb)).toEqual(bollingerSignals([{ close: 7 }, { close: 10 }, { close: 10 }], bb));
  });
});
