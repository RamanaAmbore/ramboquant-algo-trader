import { describe, it, expect } from 'vitest';
import {
  LIVE_GATES, gateNames, gateExchanges, defaultTicks, currencyMembers, newScheduleForm,
  toScheduleDto, scheduleFormError,
} from '$lib/data/exchangeSchedule';

const ROWS = [
  { id: 1, gate: 'NON-MCX', date: null, weekdays: [0, 1, 2, 3, 4], exchanges: ['NSE', 'BSE', 'NFO', 'BFO', 'CDS'] },
  { id: 2, gate: 'MCX', date: null, weekdays: [0, 1, 2], exchanges: ['MCX', 'NCO'] },
  // A stale gate on a date row must not come back as a choice.
  { id: 9, gate: 'NSE', date: '2026-01-26', weekdays: null, exchanges: ['NSE'] },
];

describe('gates and exchanges', () => {
  it('takes gate names from the default rows only', () => {
    expect(gateNames(ROWS)).toEqual(['NON-MCX', 'MCX']);
    expect(gateNames([])).toEqual(LIVE_GATES);
  });

  it('lists every exchange of the gate, with a registry fallback', () => {
    expect(gateExchanges(ROWS, 'MCX')).toEqual(['MCX', 'NCO']);
    expect(gateExchanges([], 'CURRENCY')).toEqual(['CDS', 'BCD']);
    expect(gateExchanges([], 'NON-MCX')).not.toContain('MCX');
  });

  it('names the currency-hours members of a non-currency gate', () => {
    expect(currencyMembers('NON-MCX', ['NSE', 'CDS'])).toEqual(['CDS']);
    expect(currencyMembers('CURRENCY', ['CDS', 'BCD'])).toEqual([]);
  });

  it('a new override ticks only the exchanges the gate owns', () => {
    const f = newScheduleForm(ROWS, true);
    expect(f.gate).toBe('NON-MCX');
    expect(f.exchanges).toEqual(['NSE', 'BSE', 'NFO', 'BFO']);
    expect(defaultTicks(ROWS, 'MCX', true)).toEqual(['MCX', 'NCO']);
    expect(defaultTicks([], 'CURRENCY', true)).toEqual(['CDS', 'BCD']);
    // a new default session still lists everything on the gate
    expect(newScheduleForm(ROWS, false).exchanges).toContain('CDS');
    expect(f.is_open).toBe(false);
  });
});

describe('toScheduleDto', () => {
  it('sends HH:MM:SS, no weekdays on a date row, and no row-only fields', () => {
    const dto = toScheduleDto({
      id: 5, editable: true, deletable: true, override: true, source: 'system',
      gate: 'MCX', exchanges: ['MCX'], date: '2026-11-01', weekdays: [1], session_name: ' ',
      is_open: true, open_time: '18:00', close_time: '19:15:00', snapshot_time: '',
      snapshot_reset_time: null, reason: '',
    }, ROWS);
    expect(dto).toEqual({
      gate: 'MCX', exchanges: ['MCX'], date: '2026-11-01', weekdays: null, session_name: 'regular',
      is_open: true, open_time: '18:00:00', close_time: '19:15:00', snapshot_time: null,
      snapshot_reset_time: null, reason: null,
    });
  });

  it('keeps weekdays on a default edit and copies the gate weekdays on a new session', () => {
    const base = { gate: 'MCX', exchanges: ['MCX'], date: null, session_name: 'x', is_open: false };
    expect(toScheduleDto({ ...base, id: 2, weekdays: null }, ROWS).weekdays).toBeNull();
    expect(toScheduleDto({ ...base, weekdays: null }, ROWS).weekdays).toEqual([0, 1, 2]);
    expect(toScheduleDto({ ...base, weekdays: null }, []).weekdays).toEqual([0, 1, 2, 3, 4]);
  });
});

describe('scheduleFormError', () => {
  const ok = { override: true, date: '2026-11-01', exchanges: ['MCX'], is_open: false };
  it('blocks forms that would save the wrong thing', () => {
    expect(scheduleFormError(ok)).toBeNull();
    expect(scheduleFormError({ ...ok, date: null })).toMatch(/date/);
    expect(scheduleFormError({ ...ok, exchanges: [] })).toMatch(/exchange/);
    expect(scheduleFormError({ ...ok, is_open: true, open_time: '09:00' })).toMatch(/times/);
  });
});
