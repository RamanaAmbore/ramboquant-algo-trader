import { describe, it, expect } from 'vitest';
import { humanExpiry } from '../order/chainExpiryFormat.js';

describe('humanExpiry', () => {
  it('formats ISO date with weekday', () => {
    expect(humanExpiry('2026-06-25')).toBe('25 Jun 2026 (Thu)');
  });
  it('returns empty for blank and input for invalid', () => {
    expect(humanExpiry('')).toBe('');
    expect(humanExpiry('garbage')).toBe('garbage');
  });
});
