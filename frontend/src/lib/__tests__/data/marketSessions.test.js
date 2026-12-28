/**
 * marketSessions.test.js — GAP-79 (#25): UI gates follow the backend's resolved
 * trading window; literals live only in marketSessions.js FALLBACK.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

vi.mock('$app/environment', () => ({ browser: true }));

import MARKET_HOURS_SRC from '../../marketHours.js?raw';
import {
  parseHm, setSessions, windowFor, dateKey, FALLBACK, SESSION_RESET_MIN, _resetSessionsForTests,
} from '../../data/marketSessions.js';
import {
  setServerMarketStatus, isNseOpen, isMcxOpen, isBookSnapshotGraceWindow,
  sessionBoundaryCrossedSince, _resetMarketStatusForTests, segmentOpenForExchange,
} from '../../marketHours.js';

const status = (o = {}) => ({ nse_open: false, mcx_open: false, any_open: false, is_holiday: false, ...o });
// Sunday 2026-11-08 (Muhurat): 15:35 IST = 10:05 UTC.
const MUHURAT_1535 = Date.UTC(2026, 10, 8, 10, 5, 0);
// Tuesday 2026-12-15 15:35 IST.
const TUE_1535 = Date.UTC(2026, 11, 15, 10, 5, 0);
const SESS = { nse: { open: '14:20', close: '15:40', special: true }, mcx: { open: '09:00', close: '23:55', special: false } };

describe('marketSessions', () => {
  beforeEach(() => { vi.useFakeTimers(); _resetSessionsForTests(); _resetMarketStatusForTests(); });
  afterEach(() => vi.useRealTimers());

  it('parseHm accepts HH:MM and rejects junk', () => {
    expect(parseHm('09:15')).toBe(555);
    expect(parseHm('9:05')).toBe(545);
    expect(parseHm('24:00')).toBeNull();
    expect(parseHm(null)).toBeNull();
  });

  it('falls back to the single literal table until sessions land for that IST date', () => {
    expect(windowFor('nse', '2026-12-15')).toMatchObject({ open: 555, close: 930, fromServer: false });
    setSessions(SESS, '2026-12-15');
    expect(windowFor('nse', '2026-12-15')).toMatchObject({ open: 14 * 60 + 20, close: 15 * 60 + 40, fromServer: true });
    expect(windowFor('nse', '2026-12-16').fromServer).toBe(false);      // another date: ignored
    expect(windowFor('cds', '2026-12-15').fromServer).toBe(false);      // omitted segment: fallback
  });

  it('a malformed or empty sessions payload changes nothing', () => {
    setSessions(SESS, '2026-12-15');
    setSessions({ nse: { open: 'x', close: '15:30' } }, '2026-12-15');
    setSessions(null, '2026-12-15');
    expect(windowFor('nse', '2026-12-15').close).toBe(15 * 60 + 40);
  });

  it('weekday: status older than 6 min, special window 14:20-15:40 -> NSE open at 15:39, closed by default clock', () => {
    vi.setSystemTime(TUE_1535 - 10 * 60 * 1000);
    setServerMarketStatus(status({ nse_open: true, mcx_open: true, sessions: SESS }));
    vi.setSystemTime(TUE_1535 + 4 * 60 * 1000);                          // 15:39 IST, status 14 min old
    expect(isNseOpen()).toBe(true);
    vi.setSystemTime(TUE_1535 + 6 * 60 * 1000);                          // 15:41
    expect(segmentOpenForExchange('NSE')).toBe(false);
    _resetSessionsForTests(); _resetMarketStatusForTests();
    vi.setSystemTime(TUE_1535 + 4 * 60 * 1000);
    expect(segmentOpenForExchange('NSE')).toBe(false);                   // default 15:30 cash close
  });

  it('F&O trades after cash: clock fallback and server flag (#140)', () => {
    vi.setSystemTime(TUE_1535 + 5 * 60 * 1000);                          // 15:40, no status
    expect(segmentOpenForExchange('NFO')).toBe(true);
    expect(segmentOpenForExchange('NSE')).toBe(false);
    expect(isNseOpen()).toBe(true);                                      // stock market still open
    vi.setSystemTime(TUE_1535 + 11 * 60 * 1000);                         // 15:46
    expect(segmentOpenForExchange('NFO')).toBe(false);
    expect(isNseOpen()).toBe(false);
    setServerMarketStatus(status({ nse_open: false, nfo_open: true }));
    expect(segmentOpenForExchange('BFO')).toBe(true);
    expect(segmentOpenForExchange('BSE')).toBe(false);
  });

  it('server MCX close (23:55) wins over the DST rule when present', () => {
    vi.setSystemTime(Date.UTC(2026, 6, 15, 18, 0, 0));                   // Wed 23:30 IST in US DST
    setServerMarketStatus(status({ sessions: { mcx: { open: '09:00', close: '23:55', special: false } } }));
    vi.setSystemTime(Date.UTC(2026, 6, 15, 18, 10, 0) + 7 * 60 * 1000);  // 23:47 IST, status stale
    expect(isMcxOpen()).toBe(true);
  });

  it('boundary crossing and grace window read the server window', () => {
    vi.setSystemTime(TUE_1535 - 3 * 3600 * 1000);                        // 12:35 IST
    setServerMarketStatus(status({ sessions: SESS }));
    const since = TUE_1535 - 5 * 60 * 1000;                              // 15:30 sharp
    // default NSE close is 15:30; the server window closes 15:40 -> 15:35 crosses nothing
    expect(sessionBoundaryCrossedSince(since, TUE_1535)).toBe(false);
    expect(sessionBoundaryCrossedSince(since, TUE_1535 + 6 * 60 * 1000)).toBe(true);   // 15:41 > 15:40
    vi.setSystemTime(Date.UTC(2026, 11, 15, 2, 45, 0));                  // 08:15 IST
    expect(isBookSnapshotGraceWindow()).toBe(true);
    expect(SESSION_RESET_MIN).toBe(480);
  });

  it('dateKey pads', () => expect(dateKey({ year: 2026, month: 3, day: 4 })).toBe('2026-03-04'));
});

describe('market-hour literals live in one frontend file', () => {
  it('marketHours.js has no bare hour literals', () => {
    const src = MARKET_HOURS_SRC
      .split('\n').filter((l) => !l.trim().startsWith('*') && !l.trim().startsWith('//')).join('\n');
    expect(src).not.toMatch(/\b(?:9|15|17|23)\s*\*\s*60\b/);
    expect(src).not.toMatch(/\b8\s*\*\s*60\b/);
    expect(FALLBACK.nse.open).toBe(555);
  });
});
