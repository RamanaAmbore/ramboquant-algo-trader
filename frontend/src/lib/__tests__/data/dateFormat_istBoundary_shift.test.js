// #80 (DRV-23): one shared IST "today" + calendar shift helpers.
import { describe, it, expect, vi, afterEach } from 'vitest';
import { todayIST, ymdIST, shiftYmd, daysAgoIST } from '$lib/dateFormat.js';

afterEach(() => vi.useRealTimers());
const at = (iso) => { vi.useFakeTimers(); vi.setSystemTime(new Date(iso)); };

describe('todayIST around the UTC/IST boundary', () => {
  it('23:59 UTC is already the next IST date', () => {
    at('2026-12-26T23:59:00Z');
    expect(todayIST()).toBe('2026-12-27');
  });
  it('00:10 IST (18:40 UTC prior day) is the new IST date', () => {
    at('2026-12-26T18:40:00Z');
    expect(todayIST()).toBe('2026-12-27');
    expect(new Date().toISOString().slice(0, 10)).toBe('2026-12-26'); // the old, wrong read
  });
  it('05:29 IST (23:59 UTC) still the IST date, not the UTC one', () => {
    at('2026-12-26T23:59:00Z');
    expect(ymdIST(new Date())).toBe('2026-12-27');
  });
  it('05:31 IST UTC and IST agree', () => {
    at('2026-12-27T00:01:00Z');
    expect(todayIST()).toBe('2026-12-27');
  });
});

describe('shiftYmd / daysAgoIST', () => {
  it('shifts days across month and year', () => {
    expect(shiftYmd('2027-01-02', { days: -5 })).toBe('2026-12-28');
    expect(shiftYmd('2026-12-30', { days: 3 })).toBe('2027-01-02');
  });
  it('shifts months and years', () => {
    expect(shiftYmd('2026-12-27', { months: -1 })).toBe('2026-11-27');
    expect(shiftYmd('2026-12-27', { months: -3 })).toBe('2026-09-27');
    expect(shiftYmd('2026-12-27', { years: -1 })).toBe('2025-12-27');
  });
  it('no shift is identity', () => {
    expect(shiftYmd('2026-12-27')).toBe('2026-12-27');
  });
  it('daysAgoIST counts from the IST date at 00:10 IST', () => {
    at('2026-12-26T18:40:00Z');
    expect(daysAgoIST(30)).toBe('2026-11-27');
    expect(daysAgoIST(0)).toBe('2026-12-27');
  });
});
