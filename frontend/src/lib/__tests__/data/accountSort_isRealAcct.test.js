import { describe, it, expect } from 'vitest';
import { isRealAcct } from '$lib/data/accountSort.js';

describe('isRealAcct', () => {
  it('real broker ids are routable; masked / blank are not', () => {
    expect(isRealAcct('ZG0790')).toBe(true);
    expect(isRealAcct('DH6847')).toBe(true);
    expect(isRealAcct('ZG####')).toBe(false);
    expect(isRealAcct('ZG#790')).toBe(false);
    expect(isRealAcct('')).toBe(false);
    expect(isRealAcct(null)).toBe(false);
    expect(isRealAcct(undefined)).toBe(false);
  });
});
