/**
 * segmentOpenForExchange.test.js — behavioural coverage for
 * `marketHours.js:segmentOpenForExchange()`, the open/closed translator
 * that sits on top of the shared `segmentForExchange()` classifier
 * (`$lib/data/exchangeSegment.js`, unit-tested directly in
 * `__tests__/data/exchangeSegment.test.js`). This file only covers the
 * TRANSLATION layer (segment -> isMcxOpen()/isNseOpen()/false) — the
 * classification facts themselves (which code is which segment) are
 * covered once, in exchangeSegment.test.js, not duplicated here.
 *
 * Five quality dimensions:
 *  1. SSOT   — asserts this function delegates to the real isNseOpen()/
 *              isMcxOpen() exports (same convention as
 *              marketOpenPoll.test.js's own "never a re-implementation"
 *              check), never a second independent open/closed calc.
 *  2. Perf   — pure synchronous call, no I/O.
 *  3. Stale  — pins the fail-closed `false` result for an unknown
 *              exchange code (the exact regression the 2026-10-20 2nd
 *              pass fix exists to prevent).
 *  4. Reuse  — exercises the one function both OrderTicket.svelte's
 *              `_mktOpenForExchange` and SymbolPanel.svelte's Chain-tab
 *              resolution now call into.
 *  5. UX     — a wrong answer here directly flips an operator-facing
 *              "market open/closed" badge for a whole exchange.
 */

import { describe, it, expect, vi } from 'vitest';
import { segmentOpenForExchange, isNseOpen, isMcxOpen } from '$lib/marketHours';

describe('segmentOpenForExchange — delegates to the real isNseOpen()/isMcxOpen(), fails closed for unknown codes', () => {
  it('a commodity-segment code (MCX) resolves to isMcxOpen()', () => {
    expect(segmentOpenForExchange('MCX')).toBe(isMcxOpen());
  });

  it('a commodity-segment code (NCO) resolves to isMcxOpen(), not isNseOpen()', () => {
    expect(segmentOpenForExchange('NCO')).toBe(isMcxOpen());
  });

  it('an equity-segment code (NSE) resolves to isNseOpen()', () => {
    expect(segmentOpenForExchange('NSE')).toBe(isNseOpen());
  });

  // CDS is a currency code with its own 09:00-17:00 window (exchanges.py
  // hours_group="currency"). Pinned to fixed instants so the answer never
  // depends on the wall clock the suite happens to run at.
  it('CDS follows its own currency window: open at 11:00 IST on a weekday, closed at 20:00 IST when MCX is open', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-12-16T05:30:00Z')); // Wed 11:00 IST
      expect(segmentOpenForExchange('CDS')).toBe(true);
      expect(segmentOpenForExchange('NSE')).toBe(isNseOpen());

      vi.setSystemTime(new Date('2026-12-16T14:30:00Z')); // Wed 20:00 IST
      expect(isMcxOpen()).toBe(true);
      expect(isNseOpen()).toBe(false);
      // Never resolves to MCX hours (the 2026-10-20 regression).
      expect(segmentOpenForExchange('CDS')).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it('an unrecognized exchange code is fail-closed false, never the permissive any-segment-open check', () => {
    expect(segmentOpenForExchange('XYZ')).toBe(false);
  });

  it('an empty string is fail-closed false', () => {
    expect(segmentOpenForExchange('')).toBe(false);
  });
});
