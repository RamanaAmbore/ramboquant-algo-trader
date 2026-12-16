/**
 * marketHoursFreshness.test.js — 2026-12-16 audit 2C/2D.
 * Server market status must not be authoritative forever: stale (>2 min)
 * triggers a re-fetch, very stale (>6 min) falls back to the IST clock,
 * a crossed session boundary forces a re-fetch, CDS/BCD read `cds_open`.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

vi.mock('$app/environment', () => ({ browser: true }));

import {
  setServerMarketStatus, isNseOpen, isMcxOpen, isMarketOpen, segmentOpenForExchange,
  refreshMarketStatusIfStale, sessionBoundaryCrossedSince, createMarketOpenPoll,
  _resetMarketStatusForTests, marketStatusAgeMs,
} from '../marketHours.js';

// Tuesday 2026-12-15 11:00 IST = 05:30 UTC (NSE + MCX open by the clock).
const TUE_11_IST = Date.UTC(2026, 11, 15, 5, 30, 0);
// Tuesday 2026-12-15 18:00 IST = 12:30 UTC (NSE closed, MCX open).
const TUE_18_IST = Date.UTC(2026, 11, 15, 12, 30, 0);

const status = (o = {}) => ({ nse_open: false, mcx_open: false, any_open: false, is_holiday: false, ...o });

describe('server market status freshness', () => {
  beforeEach(() => { vi.useFakeTimers(); vi.setSystemTime(TUE_11_IST); _resetMarketStatusForTests(); });
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

  it('a fresh status is authoritative (holiday: clock says open, server says closed)', () => {
    setServerMarketStatus(status());
    expect(isNseOpen()).toBe(false);
    expect(isMcxOpen()).toBe(false);
  });

  it('a status older than 6 min is ignored and the IST clock takes over', () => {
    setServerMarketStatus(status());
    vi.advanceTimersByTime(7 * 60 * 1000);
    expect(isNseOpen()).toBe(true);   // 11:07 IST Tuesday
    expect(isMcxOpen()).toBe(true);
    expect(isMarketOpen()).toBe(true);
  });

  it('a stale overnight tab does not show everything closed in the morning', () => {
    vi.setSystemTime(Date.UTC(2026, 11, 14, 17, 0, 0));      // Mon 22:30 IST
    setServerMarketStatus(status());                           // all closed
    vi.setSystemTime(Date.UTC(2026, 11, 15, 4, 0, 0));        // Tue 09:30 IST
    expect(isNseOpen()).toBe(true);
  });

  it('marketStatusAgeMs is Infinity before any poll and grows afterwards', () => {
    expect(marketStatusAgeMs()).toBe(Infinity);
    setServerMarketStatus(status());
    vi.advanceTimersByTime(5000);
    expect(marketStatusAgeMs()).toBe(5000);
  });

  it('refreshMarketStatusIfStale: no fetch while fresh, fetch once older than 2 min, throttled', async () => {
    const fetchMock = vi.fn(async () => ({ ok: true, json: async () => status({ nse_open: true, any_open: true }) }));
    vi.stubGlobal('fetch', fetchMock);
    setServerMarketStatus(status());
    expect(await refreshMarketStatusIfStale()).toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
    vi.advanceTimersByTime(121 * 1000);
    expect(await refreshMarketStatusIfStale()).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(isNseOpen()).toBe(true);                    // refreshed copy landed
    // a failing backend is not hammered
    fetchMock.mockImplementation(async () => /** @type {any} */ ({ ok: false }));
    vi.advanceTimersByTime(121 * 1000);
    expect(await refreshMarketStatusIfStale()).toBe(true);
    expect(await refreshMarketStatusIfStale()).toBe(false);   // within 20s gap
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('a session boundary crossed since the status landed forces a re-fetch even when < 2 min old', async () => {
    const fetchMock = vi.fn(async () => ({ ok: true, json: async () => status({ nse_open: true, any_open: true }) }));
    vi.stubGlobal('fetch', fetchMock);
    vi.setSystemTime(Date.UTC(2026, 11, 15, 3, 44, 30));      // 09:14:30 IST
    setServerMarketStatus(status());
    vi.advanceTimersByTime(60 * 1000);                         // 09:15:30 IST — NSE open crossed
    expect(await refreshMarketStatusIfStale()).toBe(true);
  });

  it('sessionBoundaryCrossedSince: 09:15 / 15:30 / 17:00 on a weekday, none on a Sunday', () => {
    const at = (h, m) => Date.UTC(2026, 11, 15, h, m) - 330 * 60000;
    expect(sessionBoundaryCrossedSince(at(9, 10), at(9, 20))).toBe(true);
    expect(sessionBoundaryCrossedSince(at(15, 0), at(15, 40))).toBe(true);
    expect(sessionBoundaryCrossedSince(at(16, 0), at(16, 30))).toBe(false);
    expect(sessionBoundaryCrossedSince(at(16, 50), at(17, 5))).toBe(true);
    const sun = (h, m) => Date.UTC(2026, 11, 13, h, m) - 330 * 60000;
    expect(sessionBoundaryCrossedSince(sun(9, 10), sun(9, 20))).toBe(false);
  });

  it('shared 30s tick calls the refresh hook; a throwing hook never breaks the tick', () => {
    let tick = () => {};
    const refreshIfStale = vi.fn(() => { throw new Error('boom'); });
    const poll = createMarketOpenPoll({
      setIntervalFn: (fn) => { tick = fn; return 1; }, clearIntervalFn: vi.fn(),
      onStatusChange: () => () => {}, refreshIfStale,
    });
    const onChange = vi.fn();
    poll.start(onChange);
    tick();
    expect(refreshIfStale).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledTimes(2);
  });
});

describe('CDS / BCD currency-derivative hours', () => {
  beforeEach(() => { vi.useFakeTimers(); _resetMarketStatusForTests(); });
  afterEach(() => vi.useRealTimers());

  it('uses status.cds_open when the backend sends it (open at 16:00 when NSE is closed)', () => {
    vi.setSystemTime(Date.UTC(2026, 11, 15, 10, 30));          // 16:00 IST
    setServerMarketStatus(status({ nse_open: false, cds_open: true }));
    expect(segmentOpenForExchange('CDS')).toBe(true);
    expect(segmentOpenForExchange('BCD')).toBe(true);
    expect(segmentOpenForExchange('NFO')).toBe(false);
  });

  it('without the field, behaves as before (NSE window)', () => {
    vi.setSystemTime(Date.UTC(2026, 11, 15, 10, 30));
    setServerMarketStatus(status({ nse_open: false }));
    expect(segmentOpenForExchange('CDS')).toBe(false);
    setServerMarketStatus(status({ nse_open: true }));
    expect(segmentOpenForExchange('CDS')).toBe(true);
  });

  it('with no status at all, the clock window is 09:00-17:00', () => {
    vi.setSystemTime(TUE_18_IST);
    expect(segmentOpenForExchange('CDS')).toBe(false);
    vi.setSystemTime(Date.UTC(2026, 11, 15, 10, 30));          // 16:00
    expect(segmentOpenForExchange('CDS')).toBe(true);
  });
});
