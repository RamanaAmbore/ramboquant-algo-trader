/** #103 (CFG-24): hour hints and CDS open come from the shared session data, not literals. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
vi.mock('$app/environment', () => ({ browser: true }));
import { _resetSessionsForTests, fmtHm } from '../../data/marketSessions.js';
import {
  setServerMarketStatus, sessionOpenLabel, sessionWindowLabel, nextOpenLabel,
  closeSnapshotLabel, contentRefreshLabel, sessionBoundaryCrossedSince, _resetMarketStatusForTests,
} from '../../marketHours.js';

// Tuesday 2026-12-15 12:00 IST
const TUE = new Date(Date.UTC(2026, 11, 15, 6, 30, 0));
const st = (sessions) => ({ nse_open: true, mcx_open: true, any_open: true, is_holiday: false, sessions });

describe('market hour labels', () => {
  beforeEach(() => { vi.useFakeTimers(); vi.setSystemTime(TUE); _resetSessionsForTests(); _resetMarketStatusForTests(); });
  afterEach(() => vi.useRealTimers());

  it('cold-start labels use the single fallback; CDS is 09:00-17:00', () => {
    expect(sessionWindowLabel('cds', TUE)).toBe('09:00-17:00 IST');
    expect(sessionOpenLabel('nse', TUE)).toBe('09:15 IST');
    expect(nextOpenLabel(TUE)).toBe('09:00 IST');
    expect(closeSnapshotLabel(TUE)).toBe('15:35 IST');
    expect(contentRefreshLabel()).toBe('05:30-08:00 IST');
  });
  it('labels follow server sessions (CDS differs from MCX and NSE)', () => {
    setServerMarketStatus(st({
      nse: { open: '09:15', close: '15:30' }, mcx: { open: '09:00', close: '23:55' },
      cds: { open: '09:30', close: '16:45' },
    }));
    expect(sessionWindowLabel('cds', TUE)).toBe('09:30-16:45 IST');
    expect(sessionWindowLabel('mcx', TUE)).toBe('09:00-23:55 IST');
  });
  it('a CDS-only open counts as a session boundary (not folded into MCX open)', () => {
    setServerMarketStatus(st({
      nse: { open: '09:15', close: '15:30' }, mcx: { open: '09:00', close: '23:55' },
      cds: { open: '09:07', close: '17:00' },
    }));
    const at = (h, m) => Date.UTC(2026, 11, 15, h, m) - 330 * 60000;
    expect(sessionBoundaryCrossedSince(at(9, 6), at(9, 8))).toBe(true);
    expect(sessionBoundaryCrossedSince(at(9, 8), at(9, 9))).toBe(false);
  });
  it('fmtHm pads', () => { expect(fmtHm(9 * 60 + 5)).toBe('09:05'); });
});
