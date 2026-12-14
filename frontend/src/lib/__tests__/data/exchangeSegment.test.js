/**
 * exchangeSegment.test.js — Vitest coverage for `$lib/data/exchangeSegment.js`,
 * the shared classifier that replaced two independently hand-copied
 * exchange→segment branch chains (`marketHours.js:segmentOpenForExchange`
 * and `OrderTicket.svelte:_mktOpenForExchange`), consolidated onto the
 * generated `$lib/generated/exchanges.json` registry (2026-12-14, part of
 * docs/audits/BACKLOG_COUNTRY_CODE_EXCHANGE.md Sprint 1 frontend follow-up).
 *
 * Five quality dimensions:
 *  1. SSOT   — asserts `segmentForExchange()` agrees with the generated
 *              registry's own `commodity_exchanges` / `all_exchanges`
 *              lists for every one of the 8 registered codes, rather than
 *              a second hand-typed expectation list drifting from the
 *              artifact it's supposed to describe.
 *  2. Perf   — pure synchronous Set lookups, no I/O beyond the build-time
 *              JSON import every other registry consumer already pays.
 *  3. Stale  — pins the fail-closed `null` result for an unregistered
 *              code, matching the backend's `segment_for_exchange` → None
 *              → "never wrongly allow" convention; a future regression
 *              back to "unknown defaults to equity" would be caught here.
 *  4. Reuse  — both `marketHours.js` and `OrderTicket.svelte` now import
 *              this one classifier instead of each hand-copying their own
 *              chain; this file is the direct unit coverage for that
 *              shared implementation.
 *  5. UX     — a misclassified exchange here would silently flip an
 *              operator-facing "market open/closed" badge or close-time
 *              gate for a whole exchange; this test exists specifically
 *              to catch that class of regression at the one shared point.
 */

import { describe, it, expect } from 'vitest';
import { segmentForExchange } from '$lib/data/exchangeSegment.js';
import exchangeRegistry from '$lib/generated/exchanges.json';

describe('segmentForExchange — agrees with the generated registry for every registered exchange', () => {
  for (const exch of exchangeRegistry.all_exchanges) {
    const expected = exchangeRegistry.commodity_exchanges.includes(exch) ? 'commodity' : 'equity';
    it(`${exch} -> ${expected}`, () => {
      expect(segmentForExchange(exch)).toBe(expected);
    });
  }

  it('every commodity_exchanges member classifies as commodity (never equity)', () => {
    for (const exch of exchangeRegistry.commodity_exchanges) {
      expect(segmentForExchange(exch)).toBe('commodity');
    }
  });

  it('every non-commodity member of all_exchanges classifies as equity (never commodity)', () => {
    const equityOnes = exchangeRegistry.all_exchanges.filter(
      (ex) => !exchangeRegistry.commodity_exchanges.includes(ex)
    );
    expect(equityOnes.length).toBeGreaterThan(0); // sanity: registry isn't empty
    for (const exch of equityOnes) {
      expect(segmentForExchange(exch)).toBe('equity');
    }
  });

  it('covers the exact 6 equity-segment codes NSE/BSE/NFO/BFO/CDS/BCD', () => {
    for (const exch of ['NSE', 'BSE', 'NFO', 'BFO', 'CDS', 'BCD']) {
      expect(segmentForExchange(exch)).toBe('equity');
    }
  });

  it('covers the exact 2 commodity-segment codes MCX/NCO', () => {
    for (const exch of ['MCX', 'NCO']) {
      expect(segmentForExchange(exch)).toBe('commodity');
    }
  });
});

describe('segmentForExchange — fail-closed for an unregistered code (never defaults to equity)', () => {
  it('returns null for a code absent from the registry', () => {
    expect(segmentForExchange('XYZ')).toBeNull();
  });

  it('returns null for an empty string', () => {
    expect(segmentForExchange('')).toBeNull();
  });

  it('returns null for undefined/null input (no throw)', () => {
    expect(segmentForExchange(undefined)).toBeNull();
    expect(segmentForExchange(null)).toBeNull();
  });

  it('is case-sensitive — a lowercase code is treated as unknown, not normalized', () => {
    // Matches the documented contract ("already-uppercased exchange
    // code") every pre-existing call site already upholds.
    expect(segmentForExchange('mcx')).toBeNull();
  });
});
