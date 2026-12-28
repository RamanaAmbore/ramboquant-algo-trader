import { describe, it, expect } from 'vitest';
import { moverDirection } from '$lib/data/moverShape.js';

describe('moverDirection (#141)', () => {
  it('keeps the side the backend sent while the change reads 0', () => {
    expect(moverDirection({ direction: 'losers' }, 0)).toBe('losers');
    expect(moverDirection({ direction: 'winners' }, 0)).toBe('winners');
  });
  it('falls back to the sign of the change', () => {
    expect(moverDirection({ direction: null }, -1.2)).toBe('losers');
    expect(moverDirection({}, 0)).toBe('winners');
  });
});
