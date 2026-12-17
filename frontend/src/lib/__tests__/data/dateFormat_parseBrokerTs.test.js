import { describe, it, expect } from 'vitest';
import { parseBrokerTs, ymdIST, todayIST } from '$lib/dateFormat.js';

describe('parseBrokerTs', () => {
  it('naive space-separated stamp is IST by default', () => {
    expect(parseBrokerTs('2026-12-17 09:15:00').toISOString()).toBe('2026-12-17T03:45:00.000Z');
  });
  it('naive T stamp is IST too; naiveAs utc overrides (DB created_at)', () => {
    expect(parseBrokerTs('2026-12-17T09:15:00').toISOString()).toBe('2026-12-17T03:45:00.000Z');
    expect(parseBrokerTs('2026-12-17 09:15:00', { naiveAs: 'utc' }).toISOString()).toBe('2026-12-17T09:15:00.000Z');
  });
  it('zoned stamps are untouched', () => {
    expect(parseBrokerTs('2026-12-17T09:15:00Z').toISOString()).toBe('2026-12-17T09:15:00.000Z');
    expect(parseBrokerTs('2026-12-17T09:15:00+05:30').toISOString()).toBe('2026-12-17T03:45:00.000Z');
  });
  it('Date passes through; garbage is null', () => {
    const d = new Date(0);
    expect(parseBrokerTs(d)).toBe(d);
    for (const v of [null, undefined, '', 'nope', 42, new Date('x')]) expect(parseBrokerTs(/** @type {any} */ (v))).toBeNull();
  });
});

describe('ymdIST', () => {
  it('an instant just before UTC midnight is already next day in IST', () => {
    expect(ymdIST(new Date('2026-12-17T20:00:00Z'))).toBe('2026-12-18');
    expect(ymdIST(Date.parse('2026-12-17T10:00:00Z'))).toBe('2026-12-17');
  });
  it('todayIST is YYYY-MM-DD', () => { expect(todayIST()).toMatch(/^\d{4}-\d{2}-\d{2}$/); });
});
