import { describe, it, expect } from 'vitest';
import { calendarDaysToExpiry } from '$lib/dateFormat.js';
// @ts-ignore
import chainSrc from '../../order/OptionChainTab.svelte?raw';

const at = (/** @type {string} */ ist) => Date.parse(`${ist}+05:30`);

describe('calendarDaysToExpiry (#149)', () => {
  it('reads 1 all of the day before expiry, past every contract close', () => {
    for (const t of ['00:00', '15:31', '15:46', '23:58']) {
      expect(calendarDaysToExpiry('2026-12-31', at(`2026-12-30T${t}:00`))).toBe(1);
    }
  });
  it('reads 0 on expiry day from IST midnight, and never goes negative', () => {
    expect(calendarDaysToExpiry('2026-12-31', at('2026-12-31T00:01:00'))).toBe(0);
    expect(calendarDaysToExpiry('2026-12-31', at('2027-01-02T10:00:00'))).toBe(0);
  });
  it('counts whole days further out', () => {
    expect(calendarDaysToExpiry('2027-01-05', at('2026-12-30T23:00:00'))).toBe(6);
  });
  it('is null for missing or bad input', () => {
    expect(calendarDaysToExpiry('', 0)).toBeNull();
    expect(calendarDaysToExpiry('soon', 0)).toBeNull();
  });
  it('the Chain tab chip uses it', () => {
    expect(chainSrc).toContain('calendarDaysToExpiry(iso)');
  });
});
