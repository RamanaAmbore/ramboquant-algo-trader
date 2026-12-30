/**
 * resolveUnderlying.test.js — Vitest unit tests for resolveUnderlying.js
 *
 * Five quality dimensions:
 *  1. SSOT  — exercises the exported sets and resolveUnderlying() that all
 *             chart and order surfaces rely on for exchange routing.
 *  2. Perf  — pure data — no I/O; all tests complete in < 1 ms.
 *  3. Stale — guards that MCX_COMMODITIES / CDS_CURRENCIES stay in sync with
 *             backend MCX_VIRTUAL_ROOTS / CDS_VIRTUAL_ROOTS so discontinued or
 *             missing contracts are caught at test time.
 *  4. Reuse — resolveUnderlying() is the single routing boundary used by
 *             ChartWorkspace, OrderTicket, and DerivativesPage.
 *  5. UX    — correct exchange routing prevents chart empty-bars and wrong
 *             historical API responses for CDS and MCX symbols.
 */

import { describe, it, expect, afterEach } from 'vitest';
import {
  MCX_COMMODITIES,
  CDS_CURRENCIES,
  KITE_INDEX_QUOTE_KEY_TO_ROOT,
  INDEX_LTP_KEY,
  resolveUnderlying,
  resolveAnchorToTradeable,
  resolveUnderlyingTradingsymbol,
  pickUnderlyingSpot,
  resolvePayoffBasis,
  resolveUnderlyingPrevClose,
  buildUndLiveFallbackEntry,
  resolveUnderlyingSpotTriple,
  resolveAnchorContractSpot,
  pickHeldAnchorContract,
  resolveDisplayUnderlyingTs,
  resolveChainHeaderChip,
  filterHeldRowsByContractMonth,
  filterHeldRowsByExpiryIso,
  resolvePayoffSpotState,
} from '$lib/data/resolveUnderlying.js';
import { decomposeSymbol } from '$lib/data/decomposeSymbol.js';
import { seedRootMap } from '$lib/data/rootOf.js';

// ── Fix #14: MCX_COMMODITIES must match backend MCX_VIRTUAL_ROOTS ─────────────

describe('MCX_COMMODITIES — sync with backend MCX_VIRTUAL_ROOTS', () => {
  // Backend MCX_VIRTUAL_ROOTS (from symbol_resolver.py):
  // CRUDEOIL, CRUDEOILM, NATURALGAS, NATGASMINI,
  // GOLD, GOLDM, GOLDGUINEA, GOLDPETAL,
  // SILVER, SILVERM, SILVERMIC,
  // COPPER, ZINC, LEAD, ALUMINIUM, NICKEL,
  // MENTHAOIL, COTTON, CPO

  const EXPECTED_PRESENT = [
    'CRUDEOIL', 'CRUDEOILM', 'NATURALGAS', 'NATGASMINI',
    'GOLD', 'GOLDM', 'GOLDGUINEA', 'GOLDPETAL',
    'SILVER', 'SILVERM', 'SILVERMIC',
    'COPPER', 'ZINC', 'LEAD', 'ALUMINIUM', 'NICKEL',
    'MENTHAOIL', 'COTTON', 'CPO',
  ];

  // These were removed because they are discontinued contracts not present
  // in the backend MCX_VIRTUAL_ROOTS.
  const EXPECTED_ABSENT = [
    'GOLDMINI', 'SILVERMINI', 'ZINCMINI', 'LEADMINI',
    'ALUMINI', 'CASTORSEED', 'KAPAS', 'CARDAMOM',
  ];

  for (const sym of EXPECTED_PRESENT) {
    it(`contains '${sym}'`, () => {
      expect(MCX_COMMODITIES.has(sym)).toBe(true);
    });
  }

  for (const sym of EXPECTED_ABSENT) {
    it(`does NOT contain discontinued '${sym}'`, () => {
      expect(MCX_COMMODITIES.has(sym)).toBe(false);
    });
  }

  it('contains CPO (added to match backend)', () => {
    expect(MCX_COMMODITIES.has('CPO')).toBe(true);
  });
});

// ── Fix #4: CDS_CURRENCIES must match backend CDS_VIRTUAL_ROOTS ──────────────

describe('CDS_CURRENCIES — sync with backend CDS_VIRTUAL_ROOTS', () => {
  // Backend CDS_VIRTUAL_ROOTS: USDINR, EURINR, GBPINR, JPYINR

  it('contains USDINR (original entry)', () => {
    expect(CDS_CURRENCIES.has('USDINR')).toBe(true);
  });

  it('contains EURINR (added)', () => {
    expect(CDS_CURRENCIES.has('EURINR')).toBe(true);
  });

  it('contains GBPINR (added)', () => {
    expect(CDS_CURRENCIES.has('GBPINR')).toBe(true);
  });

  it('contains JPYINR (added)', () => {
    expect(CDS_CURRENCIES.has('JPYINR')).toBe(true);
  });

  it('has exactly 4 entries matching backend', () => {
    expect(CDS_CURRENCIES.size).toBe(4);
  });
});

// ── resolveUnderlying routing for CDS symbols ─────────────────────────────────

describe('resolveUnderlying — CDS currency routing', () => {
  // findNearestFut stub that returns a resolved future for known roots.
  function makeFindFut(rootToFut) {
    return (root) => rootToFut[root] ?? null;
  }

  it('EURINR routes to fut path (not NSE equity) when future available', () => {
    const findFut = makeFindFut({
      EURINR: { s: 'EURINR26JUNFUT', e: 'CDS' },
    });
    const result = resolveUnderlying('EURINR', findFut);
    expect(result).not.toBeNull();
    expect(result.exchange).toBe('CDS');
    expect(result.tradingsymbol).toBe('EURINR26JUNFUT');
    expect(result.kind).toBe('fut');
    expect(result.underlying_group).toBe('EURINR');
  });

  it('GBPINR routes to fut path (not NSE equity) when future available', () => {
    const findFut = makeFindFut({
      GBPINR: { s: 'GBPINR26JUNFUT', e: 'CDS' },
    });
    const result = resolveUnderlying('GBPINR', findFut);
    expect(result).not.toBeNull();
    expect(result.exchange).toBe('CDS');
    expect(result.kind).toBe('fut');
  });

  it('JPYINR routes to fut path (not NSE equity) when future available', () => {
    const findFut = makeFindFut({
      JPYINR: { s: 'JPYINR26JUNFUT', e: 'CDS' },
    });
    const result = resolveUnderlying('JPYINR', findFut);
    expect(result).not.toBeNull();
    expect(result.exchange).toBe('CDS');
    expect(result.kind).toBe('fut');
  });

  it('EURINR returns null when no nearest future is available', () => {
    const result = resolveUnderlying('EURINR', () => null);
    expect(result).toBeNull();
  });

  it('USDINR still resolves correctly (existing behaviour preserved)', () => {
    const findFut = makeFindFut({
      USDINR: { s: 'USDINR26JUNFUT', e: 'CDS' },
    });
    const result = resolveUnderlying('USDINR', findFut);
    expect(result).not.toBeNull();
    expect(result.exchange).toBe('CDS');
    expect(result.tradingsymbol).toBe('USDINR26JUNFUT');
  });
});

// ── KITE_INDEX_QUOTE_KEY_TO_ROOT completeness (Fix #18 reference) ─────────────

describe('KITE_INDEX_QUOTE_KEY_TO_ROOT — SENSEX and BANKEX present', () => {
  it('contains SENSEX → SENSEX', () => {
    expect(KITE_INDEX_QUOTE_KEY_TO_ROOT['SENSEX']).toBe('SENSEX');
  });

  it('contains BANKEX → BANKEX', () => {
    expect(KITE_INDEX_QUOTE_KEY_TO_ROOT['BANKEX']).toBe('BANKEX');
  });

  it('contains all 7 index keys from resolveUnderlying', () => {
    expect(Object.keys(KITE_INDEX_QUOTE_KEY_TO_ROOT)).toHaveLength(7);
  });
});

// ── resolveUnderlying — existing behaviour preserved ─────────────────────────

describe('resolveUnderlying — existing behaviour', () => {
  it('NIFTY routes to NSE spot index', () => {
    const result = resolveUnderlying('NIFTY', null);
    expect(result).not.toBeNull();
    expect(result.exchange).toBe('NSE');
    expect(result.tradingsymbol).toBe('NIFTY 50');
    expect(result.kind).toBe('spot');
  });

  it('CRUDEOIL routes to MCX future when resolver returns one', () => {
    const findFut = (root) => (root === 'CRUDEOIL' ? { s: 'CRUDEOIL26JUNFUT', e: 'MCX' } : null);
    const result = resolveUnderlying('CRUDEOIL', findFut);
    expect(result).not.toBeNull();
    expect(result.exchange).toBe('MCX');
    expect(result.kind).toBe('fut');
  });

  it('unknown equity routes to NSE spot', () => {
    const result = resolveUnderlying('RELIANCE', null);
    expect(result).not.toBeNull();
    expect(result.exchange).toBe('NSE');
    expect(result.tradingsymbol).toBe('RELIANCE');
    expect(result.kind).toBe('spot');
  });

  it('lowercase input is normalised', () => {
    const result = resolveUnderlying('nifty', null);
    expect(result).not.toBeNull();
    expect(result.underlying_group).toBe('NIFTY');
  });

  it('empty string returns null', () => {
    expect(resolveUnderlying('', null)).toBeNull();
  });
});

// ── resolveAnchorToTradeable — CDS currencies resolve via fut ─────────────────

describe('resolveAnchorToTradeable — CDS anchor resolution', () => {
  it('EURINR resolves to nearest future when instruments are warm', () => {
    const findFut = (root) => (root === 'EURINR' ? { s: 'EURINR26JUNFUT', e: 'CDS' } : null);
    const result = resolveAnchorToTradeable('EURINR', findFut);
    expect(result).toBe('EURINR26JUNFUT');
  });

  it('JPYINR resolves to nearest future', () => {
    const findFut = (root) => (root === 'JPYINR' ? { s: 'JPYINR26JUNFUT', e: 'CDS' } : null);
    const result = resolveAnchorToTradeable('JPYINR', findFut);
    expect(result).toBe('JPYINR26JUNFUT');
  });
});

// ── Bug C: _NEXT virtual roots in resolveUnderlying ──────────────────────────

describe('resolveUnderlying — _NEXT virtual roots', () => {
  it('CRUDEOIL_NEXT → MCX exchange, underlying_group=CRUDEOIL, kind=fut', () => {
    const findFut = (root) => (root === 'CRUDEOIL' ? { s: 'CRUDEOILM26SEPFUT', e: 'MCX' } : null);
    const result = resolveUnderlying('CRUDEOIL_NEXT', findFut);
    expect(result).not.toBeNull();
    expect(result.exchange).toBe('MCX');
    expect(result.underlying_group).toBe('CRUDEOIL');
    expect(result.kind).toBe('fut');
    expect(result.tradingsymbol).toBe('CRUDEOILM26SEPFUT');
  });

  it('USDINR_NEXT → CDS exchange, underlying_group=USDINR, kind=fut', () => {
    const findFut = (root) => (root === 'USDINR' ? { s: 'USDINR26SEPFUT', e: 'CDS' } : null);
    const result = resolveUnderlying('USDINR_NEXT', findFut);
    expect(result).not.toBeNull();
    expect(result.exchange).toBe('CDS');
    expect(result.underlying_group).toBe('USDINR');
    expect(result.kind).toBe('fut');
  });

  it('EURINR_NEXT → CDS exchange, underlying_group=EURINR', () => {
    const findFut = (root) => (root === 'EURINR' ? { s: 'EURINR26SEPFUT', e: 'CDS' } : null);
    const result = resolveUnderlying('EURINR_NEXT', findFut);
    expect(result).not.toBeNull();
    expect(result.exchange).toBe('CDS');
    expect(result.underlying_group).toBe('EURINR');
  });

  it('RELIANCE (bare) → NSE spot, tradingsymbol=RELIANCE, underlying_group=RELIANCE', () => {
    const result = resolveUnderlying('RELIANCE', null);
    expect(result).not.toBeNull();
    expect(result.exchange).toBe('NSE');
    expect(result.tradingsymbol).toBe('RELIANCE');
    expect(result.underlying_group).toBe('RELIANCE');
  });

  it('NIFTY26JUNFUT passes through to NSE with tradingsymbol preserved', () => {
    const result = resolveUnderlying('NIFTY26JUNFUT', null);
    expect(result).not.toBeNull();
    expect(result.exchange).toBe('NSE');
    expect(result.tradingsymbol).toBe('NIFTY26JUNFUT');
  });

  it('CRUDEOIL (bare root, no _NEXT) still routes to MCX front-month', () => {
    const findFut = (root) => (root === 'CRUDEOIL' ? { s: 'CRUDEOIL26JUNFUT', e: 'MCX' } : null);
    const result = resolveUnderlying('CRUDEOIL', findFut);
    expect(result).not.toBeNull();
    expect(result.exchange).toBe('MCX');
    expect(result.underlying_group).toBe('CRUDEOIL');
    expect(result.kind).toBe('fut');
  });
});

// ── §5: _NEXT means back/next-month, not front-month ─────────────────────────
//
// rootOf.js / ChartWorkspace.svelte establish `_NEXT` as meaning the
// BACK-month contract (e.g. CRUDEOIL_NEXT → CRUDEOIL26JULFUT when
// front-month is CRUDEOIL26JUNFUT) — resolveUnderlying() must resolve it
// the same way (via rootOf.js's seeded two-slot map), not silently
// collapse it to front-month via findNearestFut. These tests seed
// rootOf.js's map directly (seedRootMap) so the back-month slot actually
// differs from the findNearestFut front-month stub, proving the two
// resolutions diverge — the earlier "_NEXT virtual roots" describe block
// above doesn't seed the map, so it only exercises the cold-cache
// fallback path (front-month), not this back-month-resolved path.

describe('resolveUnderlying — _NEXT resolves to BACK-month, not front-month (§5)', () => {
  afterEach(() => {
    seedRootMap({}, {}); // reset module-level state between tests
  });

  it('CRUDEOIL_NEXT resolves to the back-month slot, diverging from findNearestFut front-month', () => {
    seedRootMap({ CRUDEOIL: ['CRUDEOIL26JUNFUT', 'CRUDEOIL26JULFUT'] }, {});
    // findNearestFut stub only knows the front-month contract — if
    // resolveUnderlying fell back to it for _NEXT, the test would see
    // CRUDEOIL26JUNFUT (front) instead of CRUDEOIL26JULFUT (back).
    const findFut = (root) => (root === 'CRUDEOIL' ? { s: 'CRUDEOIL26JUNFUT', e: 'MCX' } : null);
    const result = resolveUnderlying('CRUDEOIL_NEXT', findFut);
    expect(result).not.toBeNull();
    expect(result.tradingsymbol).toBe('CRUDEOIL26JULFUT');
    expect(result.tradingsymbol).not.toBe('CRUDEOIL26JUNFUT');
    expect(result.exchange).toBe('MCX');
    expect(result.kind).toBe('fut');
    expect(result.underlying_group).toBe('CRUDEOIL');
    expect(result.quoteKey).toBe('MCX:CRUDEOIL26JULFUT');
  });

  it('CRUDEOIL (no _NEXT) still resolves to front-month even when the back-month map is seeded', () => {
    seedRootMap({ CRUDEOIL: ['CRUDEOIL26JUNFUT', 'CRUDEOIL26JULFUT'] }, {});
    const findFut = (root) => (root === 'CRUDEOIL' ? { s: 'CRUDEOIL26JUNFUT', e: 'MCX' } : null);
    const result = resolveUnderlying('CRUDEOIL', findFut);
    expect(result.tradingsymbol).toBe('CRUDEOIL26JUNFUT');
  });

  it('USDINR_NEXT resolves to the back-month CDS slot', () => {
    seedRootMap({}, { USDINR: ['USDINR26JUNFUT', 'USDINR26JULFUT'] });
    const findFut = (root) => (root === 'USDINR' ? { s: 'USDINR26JUNFUT', e: 'CDS' } : null);
    const result = resolveUnderlying('USDINR_NEXT', findFut);
    expect(result.tradingsymbol).toBe('USDINR26JULFUT');
    expect(result.exchange).toBe('CDS');
  });

  it('back-month slot absent (front-only map): falls through to findNearestFut front-month rather than returning nothing', () => {
    seedRootMap({ CRUDEOIL: ['CRUDEOIL26JUNFUT'] }, {}); // no back-month slot
    const findFut = (root) => (root === 'CRUDEOIL' ? { s: 'CRUDEOIL26JUNFUT', e: 'MCX' } : null);
    const result = resolveUnderlying('CRUDEOIL_NEXT', findFut);
    expect(result).not.toBeNull();
    expect(result.tradingsymbol).toBe('CRUDEOIL26JUNFUT');
  });

  it('cold map (not seeded at all): falls through to findNearestFut front-month', () => {
    const findFut = (root) => (root === 'CRUDEOIL' ? { s: 'CRUDEOIL26JUNFUT', e: 'MCX' } : null);
    const result = resolveUnderlying('CRUDEOIL_NEXT', findFut);
    expect(result).not.toBeNull();
    expect(result.tradingsymbol).toBe('CRUDEOIL26JUNFUT');
  });
});

// ── Bug C: _NEXT virtual roots in resolveAnchorToTradeable ───────────────────

describe('resolveAnchorToTradeable — _NEXT virtual roots', () => {
  it('EURINR_NEXT resolves to the back-month contract via findNearestFut', () => {
    // The back-month resolver returns the nearest future for the bare root;
    // resolveAnchorToTradeable strips _NEXT before the lookup.
    const findFut = (root) => (root === 'EURINR' ? { s: 'EURINR26SEPFUT', e: 'CDS' } : null);
    const result = resolveAnchorToTradeable('EURINR_NEXT', findFut);
    expect(result).toBe('EURINR26SEPFUT');
  });

  it('CRUDEOIL_NEXT resolves to the nearest future for CRUDEOIL root', () => {
    const findFut = (root) => (root === 'CRUDEOIL' ? { s: 'CRUDEOILM26SEPFUT', e: 'MCX' } : null);
    const result = resolveAnchorToTradeable('CRUDEOIL_NEXT', findFut);
    expect(result).toBe('CRUDEOILM26SEPFUT');
  });
});

// ── resolveUnderlyingTradingsymbol — shared front-month resolution boundary ──
// Used by underlyingSpotStore.svelte.js's getUnderlyingSpot() (NavStrip) and
// the derivatives page's Snapshot/_undLive + liveSpot resolution — the fix
// that unifies all three surfaces onto the same front-month contract
// (operator-confirmed Option B: always front-month, everywhere).

describe('resolveUnderlyingTradingsymbol — front-month resolution', () => {
  it('NIFTY resolves to its NSE spot tradingsymbol', () => {
    expect(resolveUnderlyingTradingsymbol('NIFTY', null)).toBe('NIFTY 50');
  });

  it('CRUDEOIL resolves to the front-month future when the resolver is warm', () => {
    const findFut = (root) => (root === 'CRUDEOIL' ? { s: 'CRUDEOIL26JUNFUT', e: 'MCX' } : null);
    expect(resolveUnderlyingTradingsymbol('CRUDEOIL', findFut)).toBe('CRUDEOIL26JUNFUT');
  });

  it('CRUDEOIL_NEXT strips the _NEXT suffix and calls findNearestFut with the bare root, returning front-month', () => {
    let calledWith = null;
    const findFut = (root) => {
      calledWith = root;
      return root === 'CRUDEOIL' ? { s: 'CRUDEOILM26SEPFUT', e: 'MCX' } : null;
    };
    const result = resolveUnderlyingTradingsymbol('CRUDEOIL_NEXT', findFut);
    expect(calledWith).toBe('CRUDEOIL');
    expect(result).toBe('CRUDEOILM26SEPFUT'); // front-month, not a far-month/anchor contract
  });

  it('cold instruments cache: MCX root with no resolvable future falls back to the bare root (never null/undefined)', () => {
    const result = resolveUnderlyingTradingsymbol('GOLDM', () => null);
    expect(result).toBe('GOLDM');
  });

  it('cold instruments cache: CDS root with no resolvable future falls back to the bare root (never null/undefined)', () => {
    // resolveUnderlying() returns null for CDS with no future — the wrapper
    // must still hand back a usable string, not null, so callers (e.g.
    // liveSnap(ts)) never get a broken lookup key.
    const result = resolveUnderlyingTradingsymbol('USDINR', () => null);
    expect(result).toBe('USDINR');
  });

  it('unknown equity passes through unchanged (already tradeable)', () => {
    expect(resolveUnderlyingTradingsymbol('RELIANCE', null)).toBe('RELIANCE');
  });

  it('lowercase input is normalised to uppercase', () => {
    expect(resolveUnderlyingTradingsymbol('reliance', null)).toBe('RELIANCE');
  });

  it('empty string falls back to empty string, not null/undefined', () => {
    expect(resolveUnderlyingTradingsymbol('', null)).toBe('');
  });
});

// ============================================================================
// pickUnderlyingSpot — the single shared tier-order spot resolver
// (2026-09, Commit 4). Extracted from underlyingSpotStore.svelte.js's
// getUnderlyingSpot so the tier order is testable under plain Vitest.
// ============================================================================

describe('pickUnderlyingSpot', () => {
  it('NIFTY resolves through the ts mapper (bare root never has a live tick under its own key)', () => {
    const snaps = { 'NIFTY 50': { ltp: 24500 } };
    const getSnap = (sym) => snaps[sym];
    const v = pickUnderlyingSpot('NIFTY', resolveUnderlyingTradingsymbol, getSnap, {}, null);
    expect(v).toBe(24500);
  });

  it('cold start: no tick on the resolved tradingsymbol but a bare-root snapshot exists → bare-root value', () => {
    // e.g. a cold instruments cache resolves an MCX root to its own bare-
    // root stub (kind: 'mcx'), which never ticks under its own name — but
    // some OTHER path (e.g. a direct root-keyed publish) may still have
    // populated a bare-root snapshot.
    const snaps = { GOLDM: { ltp: 150736 } };
    const getSnap = (sym) => snaps[sym];
    const v = pickUnderlyingSpot('GOLDM', () => 'GOLDM26JUNFUT', getSnap, {}, null);
    expect(v).toBe(150736);
  });

  it('only a batchQuote-cache entry exists (no live tick on either key) → quote value', () => {
    const getSnap = () => undefined;
    const quotes = { CRUDEOIL: { ltp: 5788 } };
    const v = pickUnderlyingSpot('CRUDEOIL', () => 'CRUDEOIL26JUNFUT', getSnap, quotes, null);
    expect(v).toBe(5788);
  });

  it('nothing resolvable anywhere → 0, not null/undefined/NaN', () => {
    const getSnap = () => undefined;
    const v = pickUnderlyingSpot('UNKNOWNROOT', () => 'UNKNOWNROOT', getSnap, {}, null);
    expect(v).toBe(0);
  });

  it('resolved-tradingsymbol tick takes priority over both the bare-root tick and the quote cache', () => {
    const snaps = { 'CRUDEOIL26JUNFUT': { ltp: 5900 }, CRUDEOIL: { ltp: 1 } };
    const getSnap = (sym) => snaps[sym];
    const quotes = { CRUDEOIL: { ltp: 5788 } };
    const v = pickUnderlyingSpot('CRUDEOIL', () => 'CRUDEOIL26JUNFUT', getSnap, quotes, null);
    expect(v).toBe(5900);
  });

  // ── 2026-12-01 anchor-consistency fix ──────────────────────────────────
  it('anchorTs present with a live tick: returns the anchor tick, ignoring resolveTs/quotes entirely', () => {
    const snaps = { GOLD26FEBFUT: { ltp: 149800 }, GOLD26DECFUT: { ltp: 999999 } };
    const getSnap = (sym) => snaps[sym];
    const quotes = { GOLD: { ltp: 1 } };
    const v = pickUnderlyingSpot('GOLD', () => 'GOLD26DECFUT', getSnap, quotes, null, 'GOLD26FEBFUT');
    expect(v).toBe(149800);
  });

  it('anchorTs present with no live tick: returns 0 — never falls through to quotes[root] (front-month-cached)', () => {
    const getSnap = () => undefined;
    const quotes = { GOLD: { ltp: 999999 } };
    const v = pickUnderlyingSpot('GOLD', () => 'GOLD26DECFUT', getSnap, quotes, null, 'GOLD26FEBFUT');
    expect(v).toBe(0);
  });

  // ── 2026-12-14 Fix A sibling — tier-3 (quotes[root]) age gate ───────────
  // `quotes` is underlyingSpotStore's own batchQuote cache, a separate map
  // from the symbolStore snapshots tiers 1/2 read — it needs its own
  // explicit staleness check here, since Fix A's write-side gate only
  // stops a MISSING quote key from re-stamping `ltp_at`; a value that
  // genuinely stopped refreshing still ages normally and must not be
  // read back as current forever.

  it('tier-3 entry with a FRESH ltp_at is trusted', () => {
    const getSnap = () => undefined;
    const quotes = { CRUDEOIL: { ltp: 5788, ltp_at: Date.now() - 1000 } };
    const v = pickUnderlyingSpot('CRUDEOIL', () => 'CRUDEOIL26JUNFUT', getSnap, quotes, null);
    expect(v).toBe(5788);
  });

  it('tier-3 entry whose ltp_at has aged past the 7-day STALE_READ_MAX_MS ceiling falls through to 0, not the stale value', () => {
    const getSnap = () => undefined;
    const EIGHT_DAYS_MS = 8 * 24 * 60 * 60 * 1000;
    const quotes = { CRUDEOIL: { ltp: 5788, ltp_at: Date.now() - EIGHT_DAYS_MS } };
    const v = pickUnderlyingSpot('CRUDEOIL', () => 'CRUDEOIL26JUNFUT', getSnap, quotes, null);
    expect(v).toBe(0);
  });

  it('tier-3 entry with NO ltp_at at all (pre-fix cache contents, or a plain test fixture) is unknown age — trusted, never gated', () => {
    const getSnap = () => undefined;
    const quotes = { CRUDEOIL: { ltp: 5788 } }; // no ltp_at field
    const v = pickUnderlyingSpot('CRUDEOIL', () => 'CRUDEOIL26JUNFUT', getSnap, quotes, null);
    expect(v).toBe(5788);
  });

  it('tier-3 age gate never shortens the ceiling below the SAME 7-day window persistentCache\'s own STALE_READ_MAX_MS uses (no regression to the tab-return SWR fix)', () => {
    const getSnap = () => undefined;
    const SIX_DAYS_MS = 6 * 24 * 60 * 60 * 1000; // within the 7-day ceiling
    const quotes = { CRUDEOIL: { ltp: 5788, ltp_at: Date.now() - SIX_DAYS_MS } };
    const v = pickUnderlyingSpot('CRUDEOIL', () => 'CRUDEOIL26JUNFUT', getSnap, quotes, null);
    expect(v).toBe(5788);
  });

  it('a stale tier-3 entry still falls through correctly even when tiers 1/2 also have nothing (end-to-end: returns 0, not NaN/undefined)', () => {
    const getSnap = () => undefined;
    const EIGHT_DAYS_MS = 8 * 24 * 60 * 60 * 1000;
    const quotes = { GOLDM: { ltp: 150736, ltp_at: Date.now() - EIGHT_DAYS_MS } };
    const v = pickUnderlyingSpot('GOLDM', () => 'GOLDM26JUNFUT', getSnap, quotes, null);
    expect(v).toBe(0);
    expect(Number.isNaN(v)).toBe(false);
  });
});

// ============================================================================
// resolveUnderlyingPrevClose — held-instruments-only P.Close basis
// (2026-09, Commit 8, operator-confirmed scope). A held position/holding
// row's own `prev_close` is ALREADY the backend-corrected daily_book.ltp
// value (per CLAUDE.md's close_price/ltp invariant) — this function only
// finds the held row matching the underlying's own resolved tradingsymbol
// and prefers it over the explicit, clearly-labeled Kite-sourced fallback.
// ============================================================================

describe('resolveUnderlyingPrevClose', () => {
  it('held future-as-underlying: uses the matching position row\'s own prev_close (already daily_book.ltp-sourced), tagged source:"held"', () => {
    const rows = [
      { symbol: 'GOLDM24SEPFUT', prev_close: 150000 },
      { symbol: 'GOLDM24SEP150000CE', prev_close: 200 }, // different symbol — not a match
    ];
    const result = resolveUnderlyingPrevClose(rows, 'GOLDM24SEPFUT', 149000 /* kiteClose, deliberately different */);
    expect(result).toEqual({ value: 150000, source: 'held' });
  });

  it('pure/unheld index case: no matching held row → falls back to the explicit kiteClose, tagged source:"kite"', () => {
    const rows = [{ symbol: 'RELIANCE', prev_close: 2500 }]; // unrelated holding
    const result = resolveUnderlyingPrevClose(rows, 'NIFTY 50', 24800);
    expect(result).toEqual({ value: 24800, source: 'kite' });
  });

  it('empty rows array: falls back to kiteClose', () => {
    expect(resolveUnderlyingPrevClose([], 'NIFTY 50', 24800)).toEqual({ value: 24800, source: 'kite' });
  });

  it('a held row matches by symbol but its own prev_close is unusable (0/null) — falls through to kiteClose, not the bad held value', () => {
    const rows = [{ symbol: 'GOLDM24SEPFUT', prev_close: 0 }];
    const result = resolveUnderlyingPrevClose(rows, 'GOLDM24SEPFUT', 149000);
    expect(result).toEqual({ value: 149000, source: 'kite' });
  });

  it('neither a held row nor a usable kiteClose: returns null, tagged source:"none"', () => {
    expect(resolveUnderlyingPrevClose([], 'NIFTY 50', 0)).toEqual({ value: null, source: 'none' });
    expect(resolveUnderlyingPrevClose([], 'NIFTY 50', null)).toEqual({ value: null, source: 'none' });
  });

  it('matches by tradingsymbol field as well as symbol (position rows carry tradingsymbol, holding rows carry symbol)', () => {
    const rows = [{ tradingsymbol: 'GOLDM24SEPFUT', prev_close: 150000 }];
    const result = resolveUnderlyingPrevClose(rows, 'GOLDM24SEPFUT', 149000);
    expect(result).toEqual({ value: 150000, source: 'held' });
  });

  it('symbol match is case-insensitive', () => {
    const rows = [{ symbol: 'goldm24sepfut', prev_close: 150000 }];
    const result = resolveUnderlyingPrevClose(rows, 'GOLDM24SEPFUT', 149000);
    expect(result).toEqual({ value: 150000, source: 'held' });
  });
});

// ============================================================================
// buildUndLiveFallbackEntry — _undLive cold-start fallback (2026-09
// post-ship audit fix, D1). Regression guard: the ORIGINAL bug wrote
// `{ ltp, close: null }` unconditionally, making every downstream
// `_live ? _live.close : (_q ? _q.prev_close : null)` consumer permanently
// unable to reach its OWN prev_close fallback — P.Close/Chg% showed "—"
// for any root with no live tick yet, instead of the batchQuote-cached
// value.
// ============================================================================

describe('buildUndLiveFallbackEntry', () => {
  it('fills close from the batchQuote-cached prev_close when usable (the D1 fix)', () => {
    const entry = buildUndLiveFallbackEntry(24500, 24300);
    expect(entry).toEqual({ ltp: 24500, close: 24300 });
    // Regression guard: close must NOT be null when a real cached value exists.
    expect(entry.close).not.toBeNull();
  });

  it('close is null (not 0/NaN) when the cached prev_close is unusable (0/null/undefined)', () => {
    expect(buildUndLiveFallbackEntry(24500, 0)).toEqual({ ltp: 24500, close: null });
    expect(buildUndLiveFallbackEntry(24500, null)).toEqual({ ltp: 24500, close: null });
    expect(buildUndLiveFallbackEntry(24500, undefined)).toEqual({ ltp: 24500, close: null });
  });

  it('coerces a string-typed cached close to a number', () => {
    const entry = buildUndLiveFallbackEntry(24500, '24300');
    expect(entry.close).toBe(24300);
  });

  it('ltp passes through unchanged (caller only invokes this when ltp > 0)', () => {
    expect(buildUndLiveFallbackEntry(150736, 148500).ltp).toBe(150736);
  });
});

describe('resolveUnderlyingSpotTriple — shared LTP/Chg%/P.Close derivation for an underlying', () => {
  it('prefers undLive (live tick) over underlyingQuotes (batchQuote cache)', () => {
    const r = resolveUnderlyingSpotTriple('GOLD', {
      positions: [], holdings: [],
      undLive: { GOLD: { ltp: 149500, close: 148000 } },
      underlyingQuotes: { GOLD: { ltp: 999999, prev_close: 999999 } },
      findNearestFuture: () => null,
    });
    expect(r.ltp).toBe(149500);
    expect(r.close).toBe(148000);
    expect(r.pct).toBeCloseTo(((149500 - 148000) / 148000) * 100, 5);
  });

  it('falls back to underlyingQuotes when undLive has no entry for this underlying', () => {
    const r = resolveUnderlyingSpotTriple('GOLD', {
      positions: [], holdings: [],
      undLive: {},
      underlyingQuotes: { GOLD: { ltp: 149500, prev_close: 148000 } },
      findNearestFuture: () => null,
    });
    expect(r.ltp).toBe(149500);
    expect(r.close).toBe(148000);
  });

  it('a held position/holding row\'s own prev_close overrides the Kite-sourced close (held-instruments-only basis)', () => {
    const r = resolveUnderlyingSpotTriple('GOLD', {
      positions: [{ symbol: 'GOLD26OCTFUT', prev_close: 147000 }],
      holdings: [],
      undLive: { GOLD: { ltp: 149500, close: 148000 } },
      underlyingQuotes: {},
      findNearestFuture: () => ({ s: 'GOLD26OCTFUT', e: 'MCX', x: '2026-10-19' }),
    });
    expect(r.resolvedTs).toBe('GOLD26OCTFUT');
    expect(r.close).toBe(147000);
    expect(r.exchange).toBe('MCX');
  });

  it('returns null ltp/close/pct when no data source has anything for this underlying', () => {
    const r = resolveUnderlyingSpotTriple('UNKNOWNROOT', {
      positions: [], holdings: [], undLive: {}, underlyingQuotes: {},
      findNearestFuture: () => null,
    });
    expect(r.ltp).toBeNull();
    expect(r.close).toBeNull();
    expect(r.pct).toBeNull();
  });

  // ── 2026-12-01 anchor-consistency fix ──────────────────────────────────
  // Operator: "whatever you show in payoff layover for underlying price,
  // show it in position legs of derivatives too and snapshot and other
  // places... consistent across". A held GOLD December option's real
  // anchor is a Feb future (GOLD/GOLDM/SILVER/SILVERM trade on a wider
  // futures cycle than their options) — resolvedTs must be that anchor,
  // not the naive front-month resolution, when `decomposeSymbol` is
  // injected and a held row carries `underlying_anchor_contract`.
  it('a GOLD Dec-option position row resolves resolvedTs to its real anchor contract (GOLD26FEBFUT), not front-month', () => {
    const r = resolveUnderlyingSpotTriple('GOLD', {
      positions: [{ tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'GOLD26FEBFUT', underlying_ltp: 149800 }],
      holdings: [],
      undLive: {},
      underlyingQuotes: {},
      findNearestFuture: () => ({ s: 'GOLD26DECFUT', e: 'MCX', x: '2026-12-31' }), // naive front-month — must NOT win
      decomposeSymbol,
    });
    expect(r.resolvedTs).toBe('GOLD26FEBFUT');
  });

  it('a root with no held position still resolves resolvedTs to front-month, unchanged (CRUDEOIL, monthly-cycle, unaffected)', () => {
    const r = resolveUnderlyingSpotTriple('CRUDEOIL', {
      positions: [], holdings: [],
      undLive: {}, underlyingQuotes: {},
      findNearestFuture: () => ({ s: 'CRUDEOIL26JUNFUT', e: 'MCX', x: '2026-06-18' }),
      decomposeSymbol,
    });
    expect(r.resolvedTs).toBe('CRUDEOIL26JUNFUT');
  });

  it('omitting decomposeSymbol keeps the exact prior front-month-only behaviour (backward compat)', () => {
    const r = resolveUnderlyingSpotTriple('GOLD', {
      positions: [{ tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'GOLD26FEBFUT', underlying_ltp: 149800 }],
      holdings: [],
      undLive: {},
      underlyingQuotes: {},
      findNearestFuture: () => ({ s: 'GOLD26DECFUT', e: 'MCX', x: '2026-12-31' }),
      // decomposeSymbol intentionally omitted
    });
    expect(r.resolvedTs).toBe('GOLD26DECFUT');
  });

  // ── 2026-12-11 fix — `exchange` must describe the SAME contract
  // `resolvedTs` resolved to, never an independently-derived naive
  // front-month exchange (regression: derivatives/+page.svelte's
  // `_anchorIsTradable()` gates click-to-trade on this exact field, so a
  // disagreement silently made a genuinely tradable anchor contract look
  // non-tradable — "pressing it does not open orders"). ─────────────────
  it('exchange is MCX when the anchor-contract path resolved, even if the naive front-month resolver found nothing at all', () => {
    const r = resolveUnderlyingSpotTriple('GOLD', {
      positions: [{ tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'GOLD26FEBFUT', underlying_ltp: 149800 }],
      holdings: [],
      undLive: {},
      underlyingQuotes: {},
      // Naive resolver fails entirely (e.g. cold cache) — must NOT make
      // `exchange` empty/wrong when the anchor path already succeeded.
      findNearestFuture: () => null,
      decomposeSymbol,
    });
    expect(r.resolvedTs).toBe('GOLD26FEBFUT');
    expect(r.exchange).toBe('MCX');
  });

  it('exchange still falls back to the naive resolution when no held anchor exists (unheld/browsing-only underlying)', () => {
    const r = resolveUnderlyingSpotTriple('CRUDEOIL', {
      positions: [], holdings: [],
      undLive: {}, underlyingQuotes: {},
      findNearestFuture: () => ({ s: 'CRUDEOIL26JUNFUT', e: 'MCX', x: '2026-06-18' }),
      decomposeSymbol,
    });
    expect(r.exchange).toBe('MCX');
  });

  it('exchange falls through to the naive resolver\'s own default (NSE) when there is no held anchor, unaffected by this fix', () => {
    const r = resolveUnderlyingSpotTriple('UNKNOWNROOT', {
      positions: [], holdings: [], undLive: {}, underlyingQuotes: {},
      findNearestFuture: () => null,
      decomposeSymbol,
    });
    expect(r.exchange).toBe('NSE');
  });

  // ── 2026-12-14 fix (Fix 2) — `ltp`/`close` must never fall back to the
  // front-month batchQuote cache while `resolvedTs`/`exchange` already name
  // a real, DIFFERENT anchor contract. Sibling of the 2026-12-11 `exchange`
  // fix above — same bug class, one field over. ────────────────────────────
  it('does not substitute the front-month batchQuote price when a held anchor exists but has no live tick yet (value/label mismatch)', () => {
    const r = resolveUnderlyingSpotTriple('GOLD', {
      positions: [{ tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'GOLD26FEBFUT', underlying_ltp: 149800 }],
      holdings: [],
      undLive: {}, // no live tick on the real anchor (GOLD26FEBFUT) yet
      // Front-month batchQuote cache — a DIFFERENT contract's price. If
      // this leaked through, the pill would show this number under the
      // GOLD26FEBFUT label.
      underlyingQuotes: { GOLD: { ltp: 999999, prev_close: 148000 } },
      findNearestFuture: () => ({ s: 'GOLD26DECFUT', e: 'MCX', x: '2026-12-31' }),
      decomposeSymbol,
    });
    expect(r.resolvedTs).toBe('GOLD26FEBFUT'); // label still names the real anchor
    expect(r.ltp).toBeNull();                  // never the front-month's price
    expect(r.close).toBeNull();
    expect(r.pct).toBeNull();
  });

  it('once the anchor itself has a live tick (undLive keyed by root, anchor-aware), that value is used — no change in behaviour', () => {
    const r = resolveUnderlyingSpotTriple('GOLD', {
      positions: [{ tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'GOLD26FEBFUT', underlying_ltp: 149800 }],
      holdings: [],
      // The caller's own `undLive[root]` entry is ALREADY anchor-aware
      // (derivatives/+page.svelte's `_undLive` resolves it via
      // `resolveDisplayUnderlyingTs` before writing this map) — once
      // present, it is trusted exactly as before this fix.
      undLive: { GOLD: { ltp: 150100, close: 148200 } },
      underlyingQuotes: { GOLD: { ltp: 999999, prev_close: 999999 } },
      findNearestFuture: () => ({ s: 'GOLD26DECFUT', e: 'MCX', x: '2026-12-31' }),
      decomposeSymbol,
    });
    expect(r.resolvedTs).toBe('GOLD26FEBFUT');
    expect(r.ltp).toBe(150100);
    expect(r.close).toBe(148200);
  });

  it('still uses the underlyingQuotes (front-month batch) fallback for an unheld/browsing underlying — no anchor to disagree with', () => {
    const r = resolveUnderlyingSpotTriple('CRUDEOIL', {
      positions: [], holdings: [],
      undLive: {},
      underlyingQuotes: { CRUDEOIL: { ltp: 6500, prev_close: 6400 } },
      findNearestFuture: () => ({ s: 'CRUDEOIL26JUNFUT', e: 'MCX', x: '2026-06-18' }),
      decomposeSymbol,
    });
    expect(r.ltp).toBe(6500);
    expect(r.close).toBe(6400);
  });

  it('omitting decomposeSymbol keeps the exact prior underlyingQuotes-fallback behaviour (backward compat — no heldAnchor computed at all)', () => {
    const r = resolveUnderlyingSpotTriple('GOLD', {
      positions: [{ tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'GOLD26FEBFUT', underlying_ltp: 149800 }],
      holdings: [],
      undLive: {},
      underlyingQuotes: { GOLD: { ltp: 149999, prev_close: 148000 } },
      findNearestFuture: () => ({ s: 'GOLD26DECFUT', e: 'MCX', x: '2026-12-31' }),
      // decomposeSymbol intentionally omitted — heldAnchor can never be
      // computed, so the pre-fix fallback path is unaffected.
    });
    expect(r.resolvedTs).toBe('GOLD26DECFUT');
    expect(r.ltp).toBe(149999);
    expect(r.close).toBe(148000);
  });
});

// ============================================================================
// pickHeldAnchorContract / resolveDisplayUnderlyingTs (2026-12-01) — the
// shared "which real contract represents this held underlying" resolver,
// consumed by resolveUnderlyingSpotTriple, the derivatives page's
// _undLive/_prevClose/Snapshot-row/CSV-export sites, PositionStrip's
// anchor-subscription builder, and pulseLoad.js's collectUnderlyings.
// ============================================================================

describe('pickHeldAnchorContract', () => {
  it('returns the held row\'s anchor contract for a matching root', () => {
    const rows = [{ tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'gold26febfut' }];
    expect(pickHeldAnchorContract('GOLD', rows, decomposeSymbol)).toBe('GOLD26FEBFUT');
  });

  it('returns null when no held row matches the root', () => {
    const rows = [{ tradingsymbol: 'RELIANCE', underlying_anchor_contract: null }];
    expect(pickHeldAnchorContract('GOLD', rows, decomposeSymbol)).toBeNull();
  });

  it('returns null when a matching row exists but carries no anchor contract (e.g. a future, not an option)', () => {
    const rows = [{ tradingsymbol: 'GOLD26FEBFUT' }];
    expect(pickHeldAnchorContract('GOLD', rows, decomposeSymbol)).toBeNull();
  });

  it('does not confuse GOLD with GOLDM/GOLDPETAL (exact root match, not startsWith)', () => {
    const rows = [{ tradingsymbol: 'GOLDM26DEC50000CE', underlying_anchor_contract: 'GOLDM26FEBFUT' }];
    expect(pickHeldAnchorContract('GOLD', rows, decomposeSymbol)).toBeNull();
    expect(pickHeldAnchorContract('GOLDM', rows, decomposeSymbol)).toBe('GOLDM26FEBFUT');
  });

  it('a tie on leg count resolves to the nearest anchor month, not the first row', () => {
    const rows = [
      { tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'GOLD26FEBFUT' },
      { tradingsymbol: 'GOLD26NOV148000CE', underlying_anchor_contract: 'GOLD26JANFUT' },
    ];
    expect(pickHeldAnchorContract('GOLD', rows, decomposeSymbol)).toBe('GOLD26JANFUT');
    expect(pickHeldAnchorContract('GOLD', [...rows].reverse(), decomposeSymbol)).toBe('GOLD26JANFUT');
  });
});

describe('resolveDisplayUnderlyingTs', () => {
  it('prefers the held anchor contract over front-month', () => {
    const rows = [{ tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'GOLD26FEBFUT' }];
    const ts = resolveDisplayUnderlyingTs('GOLD', rows, decomposeSymbol, () => ({ s: 'GOLD26DECFUT', e: 'MCX' }));
    expect(ts).toBe('GOLD26FEBFUT');
  });

  it('falls back to front-month resolution when unheld', () => {
    const ts = resolveDisplayUnderlyingTs('GOLD', [], decomposeSymbol, () => ({ s: 'GOLD26DECFUT', e: 'MCX' }));
    expect(ts).toBe('GOLD26DECFUT');
  });
});

// ============================================================================
// resolveAnchorContractSpot (2026-12-01) — the shared Tier-1/Tier-2 core of
// the Payoff overlay's own payoffSpot $derived.by, extracted so every
// surface needing an anchor-priced spot resolves through IDENTICAL logic.
// ============================================================================

describe('resolveAnchorContractSpot', () => {
  it('Tier 1: returns the live tick on the anchor contract when present', () => {
    const snaps = { GOLD26FEBFUT: { ltp: 149800 } };
    const v = resolveAnchorContractSpot('GOLD26FEBFUT', 149500, (s) => snaps[s]?.ltp);
    expect(v).toBe(149800);
  });

  it('Tier 2: falls back to the numeric fallback when no live tick on the anchor', () => {
    const v = resolveAnchorContractSpot('GOLD26FEBFUT', 149500, () => undefined);
    expect(v).toBe(149500);
  });

  it('no anchor and no usable fallback: returns null (never 0/NaN)', () => {
    expect(resolveAnchorContractSpot('', 0, () => undefined)).toBeNull();
    expect(resolveAnchorContractSpot(null, null, () => undefined)).toBeNull();
  });

  it('a zero/negative live tick is not usable — falls through to the fallback', () => {
    const v = resolveAnchorContractSpot('GOLD26FEBFUT', 149500, () => 0);
    expect(v).toBe(149500);
  });
});

// ============================================================================
// resolveChainHeaderChip (Fix A, 2026-12-14 live incident: "chain strike
// prices flicker to a stale value for GOLD/GOLDM") — SymbolPanel's Chain-tab
// header price chip. Mirrors resolveDisplayUnderlyingTs + the
// resolveUnderlyingSpotTriple "never substitute a mismatched-contract
// fallback" rule, so the chip's resolved price matches the shared anchor
// resolver's output for a held GOLD/GOLDM position, and still falls back to
// front-month for an unheld/browsing-only underlying.
// ============================================================================

describe('resolveChainHeaderChip', () => {
  it('held GOLD position: resolves to the real anchor contract, not front-month', () => {
    const rows = [{ tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'GOLD26FEBFUT' }];
    const snaps = { GOLD26FEBFUT: { ltp: 149800 } };
    const r = resolveChainHeaderChip(
      'GOLD', rows, decomposeSymbol,
      () => ({ s: 'GOLD26DECFUT', e: 'MCX' }),
      (s) => snaps[s]?.ltp,
    );
    expect(r.ltpSym).toBe('GOLD26FEBFUT');
    expect(r.ltp).toBe(149800);
    expect(r.resolvedSym).toBe('GOLD26FEBFUT');
  });

  it('held GOLDM position: resolves to its own anchor, never GOLD\'s (exact root match)', () => {
    const rows = [{ tradingsymbol: 'GOLDM26DEC50000CE', underlying_anchor_contract: 'GOLDM26FEBFUT' }];
    const snaps = { GOLDM26FEBFUT: { ltp: 49800 } };
    const r = resolveChainHeaderChip(
      'GOLDM', rows, decomposeSymbol,
      () => ({ s: 'GOLDM26DECFUT', e: 'MCX' }),
      (s) => snaps[s]?.ltp,
    );
    expect(r.ltpSym).toBe('GOLDM26FEBFUT');
    expect(r.ltp).toBe(49800);
    expect(r.resolvedSym).toBe('GOLDM26FEBFUT');
  });

  it('held anchor present but not ticking yet: ltp is null — never a front-month/root substitution under the anchor\'s label', () => {
    const rows = [{ tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'GOLD26FEBFUT' }];
    // Front-month DOES have a live tick, but it is a DIFFERENT contract
    // from the real anchor — must not be shown under the anchor's label.
    const snaps = { GOLD26DECFUT: { ltp: 151900 }, GOLD: { ltp: 151900 } };
    const r = resolveChainHeaderChip(
      'GOLD', rows, decomposeSymbol,
      () => ({ s: 'GOLD26DECFUT', e: 'MCX' }),
      (s) => snaps[s]?.ltp,
    );
    expect(r.ltpSym).toBe('GOLD26FEBFUT');
    expect(r.ltp).toBeNull();
    // resolvedSym still names the anchor — a caller's secondary-field
    // lookup (e.g. day_change_pct) on this key will equally find nothing,
    // never a mismatched value borrowed from the front-month key above.
    expect(r.resolvedSym).toBe('GOLD26FEBFUT');
  });

  it('unheld/browsing-only underlying: falls back to front-month resolution exactly as before', () => {
    const snaps = { GOLD26DECFUT: { ltp: 151900 } };
    const r = resolveChainHeaderChip(
      'GOLD', [], decomposeSymbol,
      () => ({ s: 'GOLD26DECFUT', e: 'MCX' }),
      (s) => snaps[s]?.ltp,
    );
    expect(r.ltpSym).toBe('GOLD26DECFUT');
    expect(r.ltp).toBe(151900);
    expect(r.resolvedSym).toBe('GOLD26DECFUT');
  });

  it('unheld underlying with no live tick on front-month yet: falls back to the bare root tick (e.g. virtual-root alias)', () => {
    const snaps = { GOLD: { ltp: 151950 } };
    const r = resolveChainHeaderChip(
      'GOLD', [], decomposeSymbol,
      () => ({ s: 'GOLD26DECFUT', e: 'MCX' }),
      (s) => snaps[s]?.ltp,
    );
    expect(r.ltpSym).toBe('GOLD26DECFUT');
    expect(r.ltp).toBe(151950);
    // resolvedSym must be the BARE ROOT here — that's the key `ltp`
    // actually came from — never the front-month ltpSym, which has no
    // tick and would therefore carry no real day_change_pct either.
    expect(r.resolvedSym).toBe('GOLD');
  });

  it('a non-GOLD/GOLDM underlying with no held anchor behaves identically to resolveUnderlyingTradingsymbol', () => {
    const r = resolveChainHeaderChip('CRUDEOIL', [], decomposeSymbol, () => ({ s: 'CRUDEOIL26DECFUT', e: 'MCX' }), () => undefined);
    expect(r.ltpSym).toBe('CRUDEOIL26DECFUT');
    expect(r.ltp).toBeNull();
    // Neither key resolved anything — resolvedSym falls back to the bare
    // root (the last tier tried), consistent with the null ltp.
    expect(r.resolvedSym).toBe('CRUDEOIL');
  });

  it('empty root returns the root unchanged, a null ltp and a matching resolvedSym', () => {
    expect(resolveChainHeaderChip('', [], decomposeSymbol, () => null, () => undefined))
      .toEqual({ ltpSym: '', ltp: null, resolvedSym: '' });
  });

  // ── LTP/Chg% divergence regression (2026-12-14 live incident) ───────────
  // The backend publishes ticks under BOTH the front-month contract and
  // the bare-root virtual-root alias. `close`/`day_change_pct` may be
  // populated on only ONE of the two keys — whichever the tick actually
  // arrived under. `resolvedSym` must always name that SAME key `ltp`
  // itself resolved from, so a caller reading a second field (Chg%) off
  // `resolvedSym` never silently disagrees with the key `ltp` used.
  describe('resolvedSym/ltp consistency when the two symbol keys disagree', () => {
    it('front-month ticks but the bare-root alias does not: resolvedSym is the front-month key', () => {
      const snaps = { CRUDEOIL26DECFUT: { ltp: 6123.0, day_change_pct: 1.2 } };
      const r = resolveChainHeaderChip(
        'CRUDEOIL', [], decomposeSymbol,
        () => ({ s: 'CRUDEOIL26DECFUT', e: 'MCX' }),
        (s) => snaps[s]?.ltp,
      );
      expect(r.ltp).toBe(6123.0);
      expect(r.resolvedSym).toBe('CRUDEOIL26DECFUT');
      // A consumer reading day_change_pct off resolvedSym finds the real
      // value — the same key ltp itself came from.
      expect(snaps[r.resolvedSym]?.day_change_pct).toBe(1.2);
    });

    it('the bare-root alias ticks but front-month does not: resolvedSym follows ltp to the root key', () => {
      // GOLD/root alias has a tick+close; the front-month contract key
      // itself was never populated (e.g. the WS feed only ever stamped
      // the root alias for this instrument).
      const snaps = { GOLD: { ltp: 151950, day_change_pct: -0.8 } };
      const r = resolveChainHeaderChip(
        'GOLD', [], decomposeSymbol,
        () => ({ s: 'GOLD26DECFUT', e: 'MCX' }),
        (s) => snaps[s]?.ltp,
      );
      expect(r.ltp).toBe(151950);
      // Must be the ROOT key, not ltpSym (GOLD26DECFUT) — reading
      // day_change_pct off ltpSym here would wrongly find undefined even
      // though a real Chg% value exists under the key ltp actually used.
      expect(r.resolvedSym).toBe('GOLD');
      expect(r.resolvedSym).not.toBe(r.ltpSym);
      expect(snaps[r.resolvedSym]?.day_change_pct).toBe(-0.8);
      expect(snaps[r.ltpSym]).toBeUndefined();
    });
  });
});

// ============================================================================
// filterHeldRowsByContractMonth (2026-12-14, caught in review) — a
// single-contract caller (order ticket) must not let `pickHeldAnchorContract`
// borrow a DIFFERENT real expiry's anchor just because it shares the same
// root — two different real expiries of the same root can resolve to two
// genuinely different real anchor futures.
// ============================================================================

describe('filterHeldRowsByContractMonth', () => {
  it('keeps only rows whose decomposed month matches the target month (CRUDEOIL Jun/Jul case)', () => {
    const rows = [
      { tradingsymbol: 'CRUDEOIL26JUL5500CE', underlying_anchor_contract: 'CRUDEOIL26JULFUT' },
      { tradingsymbol: 'CRUDEOIL26JUN5400PE', underlying_anchor_contract: 'CRUDEOIL26JUNFUT' },
    ];
    const jun = filterHeldRowsByContractMonth(rows, decomposeSymbol, '26JUN');
    expect(jun).toHaveLength(1);
    expect(jun[0].tradingsymbol).toBe('CRUDEOIL26JUN5400PE');

    const jul = filterHeldRowsByContractMonth(rows, decomposeSymbol, '26JUL');
    expect(jul).toHaveLength(1);
    expect(jul[0].tradingsymbol).toBe('CRUDEOIL26JUL5500CE');
  });

  it('GOLD Dec ticket does not borrow a held different-strike-but-same-month Dec row\'s anchor (same month IS a match)', () => {
    const rows = [
      { tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'GOLD26FEBFUT' },
    ];
    const same = filterHeldRowsByContractMonth(rows, decomposeSymbol, '26DEC');
    expect(same).toHaveLength(1);
  });

  it('GOLD Dec ticket must not borrow a held GOLD Oct position\'s anchor (different month)', () => {
    const rows = [
      { tradingsymbol: 'GOLD26OCT145000CE', underlying_anchor_contract: 'GOLD26DECFUT' },
    ];
    const r = filterHeldRowsByContractMonth(rows, decomposeSymbol, '26DEC');
    expect(r).toHaveLength(0);
  });

  it('a null/empty target month returns an empty array — nothing to scope against', () => {
    const rows = [{ tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'GOLD26FEBFUT' }];
    expect(filterHeldRowsByContractMonth(rows, decomposeSymbol, null)).toEqual([]);
    expect(filterHeldRowsByContractMonth(rows, decomposeSymbol, '')).toEqual([]);
  });

  it('a row with no tradingsymbol/symbol is skipped, never throws', () => {
    const rows = [{ underlying_anchor_contract: 'GOLD26FEBFUT' }];
    expect(filterHeldRowsByContractMonth(rows, decomposeSymbol, '26DEC')).toEqual([]);
  });

  it('end-to-end: feeding the filtered rows into resolveChainHeaderChip only picks the same-month anchor', () => {
    const rows = [
      { tradingsymbol: 'CRUDEOIL26JUL5500CE', underlying_anchor_contract: 'CRUDEOIL26JULFUT' },
      { tradingsymbol: 'CRUDEOIL26JUN5400PE', underlying_anchor_contract: 'CRUDEOIL26JUNFUT' },
    ];
    const snaps = { CRUDEOIL26JUNFUT: { ltp: 5450 }, CRUDEOIL26JULFUT: { ltp: 5600 } };
    const filtered = filterHeldRowsByContractMonth(rows, decomposeSymbol, '26JUN');
    const r = resolveChainHeaderChip(
      'CRUDEOIL', filtered, decomposeSymbol,
      () => ({ s: 'CRUDEOIL26JUNFUT', e: 'MCX' }),
      (s) => snaps[s]?.ltp,
    );
    expect(r.ltpSym).toBe('CRUDEOIL26JUNFUT');
    expect(r.ltp).toBe(5450);
  });
});

// ============================================================================
// filterHeldRowsByExpiryIso (2026-12-14, audit follow-up to Fix A) — the
// Chain-tab header chip's own equivalent of filterHeldRowsByContractMonth
// above. A whole-chain browse has no single contract symbol to decompose a
// nominal month from, so its scope comes from a real ISO expiry date (the
// Chain tab's own `chainExpiry` $state) instead — matched via `getInstrument`
// rather than `decomposeSymbol`.
// ============================================================================

describe('filterHeldRowsByExpiryIso', () => {
  // getInstrument() stand-in: keys are tradingsymbols, values carry `.x`
  // (ISO expiry), mirroring the real instruments.js cache shape.
  const INSTRUMENTS = {
    CRUDEOIL26JULFUT: { x: '2026-07-21' },
    CRUDEOIL26JUNFUT: { x: '2026-06-18' },
    GOLD26DEC150000CE: { x: '2026-12-26' },
    GOLD26OCT145000CE: { x: '2026-10-29' },
  };
  const getInst = (/** @type {string} */ sym) => INSTRUMENTS[sym] || null;

  it('keeps only rows whose real ISO expiry matches the target (CRUDEOIL Jun/Jul case)', () => {
    const rows = [
      { tradingsymbol: 'CRUDEOIL26JULFUT', underlying_anchor_contract: 'CRUDEOIL26JULFUT' },
      { tradingsymbol: 'CRUDEOIL26JUNFUT', underlying_anchor_contract: 'CRUDEOIL26JUNFUT' },
    ];
    const jun = filterHeldRowsByExpiryIso(rows, getInst, '2026-06-18');
    expect(jun).toHaveLength(1);
    expect(jun[0].tradingsymbol).toBe('CRUDEOIL26JUNFUT');

    const jul = filterHeldRowsByExpiryIso(rows, getInst, '2026-07-21');
    expect(jul).toHaveLength(1);
    expect(jul[0].tradingsymbol).toBe('CRUDEOIL26JULFUT');
  });

  it('a different real expiry of the same root is excluded (GOLD Dec target excludes a held Oct row)', () => {
    const rows = [{ tradingsymbol: 'GOLD26OCT145000CE', underlying_anchor_contract: 'GOLD26DECFUT' }];
    expect(filterHeldRowsByExpiryIso(rows, getInst, '2026-12-26')).toEqual([]);
  });

  it('a null/empty target ISO returns an empty array — nothing to scope against', () => {
    const rows = [{ tradingsymbol: 'GOLD26DEC150000CE', underlying_anchor_contract: 'GOLD26FEBFUT' }];
    expect(filterHeldRowsByExpiryIso(rows, getInst, null)).toEqual([]);
    expect(filterHeldRowsByExpiryIso(rows, getInst, '')).toEqual([]);
    expect(filterHeldRowsByExpiryIso(rows, getInst, undefined)).toEqual([]);
  });

  it('a row with no tradingsymbol/symbol is skipped, never throws', () => {
    const rows = [{ underlying_anchor_contract: 'GOLD26FEBFUT' }];
    expect(filterHeldRowsByExpiryIso(rows, getInst, '2026-12-26')).toEqual([]);
  });

  it('a row whose symbol is not in the instruments cache (getInst returns null) is excluded, never throws', () => {
    const rows = [{ tradingsymbol: 'UNKNOWNSYM26DECFUT' }];
    expect(filterHeldRowsByExpiryIso(rows, getInst, '2026-12-26')).toEqual([]);
  });

  it('end-to-end: the exact live-incident scenario — held CRUDEOIL Jul, Chain tab browsing Jun ' +
     '— resolveChainHeaderChip never returns the Jul anchor', () => {
    const rows = [
      { tradingsymbol: 'CRUDEOIL26JULFUT', underlying_anchor_contract: 'CRUDEOIL26JULFUT' },
    ];
    const snaps = { CRUDEOIL26JULFUT: { ltp: 5600 }, CRUDEOIL26JUNFUT: { ltp: 5450 } };
    // Chain tab is browsing Jun (2026-06-18) — the held row's own real
    // expiry (Jul, 2026-07-21) does not match, so it must not be fed into
    // pickHeldAnchorContract at all.
    const filtered = filterHeldRowsByExpiryIso(rows, getInst, '2026-06-18');
    expect(filtered).toEqual([]);
    const r = resolveChainHeaderChip(
      'CRUDEOIL', filtered, decomposeSymbol,
      () => ({ s: 'CRUDEOIL26JUNFUT', e: 'MCX' }),
      (s) => snaps[s]?.ltp,
    );
    // No Jun position held — falls through to the naive front-month
    // fallback (Jun), never the held Jul position's own anchor/price.
    expect(r.ltpSym).toBe('CRUDEOIL26JUNFUT');
    expect(r.ltp).toBe(5450);
    expect(r.ltpSym).not.toBe('CRUDEOIL26JULFUT');
  });

  it('end-to-end: held CRUDEOIL Jun AND browsing Jun — the SAME-month anchor is used (positive case)', () => {
    const rows = [
      { tradingsymbol: 'CRUDEOIL26JULFUT', underlying_anchor_contract: 'CRUDEOIL26JULFUT' },
      { tradingsymbol: 'CRUDEOIL26JUNFUT', underlying_anchor_contract: 'CRUDEOIL26JUNFUT' },
    ];
    const snaps = { CRUDEOIL26JULFUT: { ltp: 5600 }, CRUDEOIL26JUNFUT: { ltp: 5450 } };
    const filtered = filterHeldRowsByExpiryIso(rows, getInst, '2026-06-18');
    const r = resolveChainHeaderChip(
      'CRUDEOIL', filtered, decomposeSymbol,
      () => ({ s: 'CRUDEOIL26JUNFUT', e: 'MCX' }),
      (s) => snaps[s]?.ltp,
    );
    expect(r.ltpSym).toBe('CRUDEOIL26JUNFUT');
    expect(r.ltp).toBe(5450);
  });
});

// ============================================================================
// resolvePayoffSpotState (Fix 1, 2026-12-14) — the three-state resolver for
// the Payoff chart's spot pill: 'ready' | 'loading' | 'error' | 'unavailable'.
// ============================================================================

describe('resolvePayoffSpotState', () => {
  it('ready whenever spot is a real value, regardless of every other signal', () => {
    expect(resolvePayoffSpotState({
      spot: 149800, stratFails: 5, hasStrategy: false, strategyStale: true,
    })).toBe('ready');
  });

  it('ready for spot === 0 (a real, if degenerate, numeric value — not null/undefined)', () => {
    expect(resolvePayoffSpotState({
      spot: 0, stratFails: 0, hasStrategy: true, strategyStale: false,
    })).toBe('ready');
  });

  it('error outranks loading — a confirmed failure shows even while strategyStale is still true', () => {
    expect(resolvePayoffSpotState({
      spot: undefined, stratFails: 1, hasStrategy: false, strategyStale: false,
    })).toBe('error');
    expect(resolvePayoffSpotState({
      spot: undefined, stratFails: 3, hasStrategy: true, strategyStale: true,
    })).toBe('error');
  });

  it('loading when no strategy has ever loaded for this underlying yet, and no failure recorded', () => {
    expect(resolvePayoffSpotState({
      spot: undefined, stratFails: 0, hasStrategy: false, strategyStale: false,
    })).toBe('loading');
  });

  it('loading while the current strategy belongs to a different (stale) underlying', () => {
    expect(resolvePayoffSpotState({
      spot: null, stratFails: 0, hasStrategy: true, strategyStale: true,
    })).toBe('loading');
  });

  it('unavailable: a current, successful fetch for THIS underlying with no recorded failure, yet still no spot', () => {
    expect(resolvePayoffSpotState({
      spot: null, stratFails: 0, hasStrategy: true, strategyStale: false,
    })).toBe('unavailable');
  });

  it('a missing stratFails is treated as 0 (defensive default, never throws)', () => {
    expect(resolvePayoffSpotState({
      spot: undefined, hasStrategy: true, strategyStale: false,
    })).toBe('unavailable');
  });
});

describe('resolvePayoffBasis — overlay LTP / CHG% share the grids\' values (#186)', () => {
  const opts = (rows, undLive) => ({ positions: rows, holdings: [], undLive, underlyingQuotes: {}, findNearestFuture: null, decomposeSymbol });
  const option = { symbol: 'GOLD26DEC125000CE', underlying_anchor_contract: 'GOLD26FEBFUT' };
  const future = { symbol: 'GOLD26FEBFUT', prev_close: 150000 };

  const both = (rows) => {
    const grid = resolveUnderlyingSpotTriple('GOLD', opts(rows, { GOLD: { ltp: 151500, close: 148000 } }));
    const overlay = resolvePayoffBasis({ grid, rows, anchor: 'GOLD26FEBFUT', anchorSpot: 1, anchorQuoteClose: 148000, stratClose: 146000 });
    return { grid, overlay };
  };

  it('held anchor future: overlay equals the grid, on the held settlement basis', () => {
    const { grid, overlay } = both([option, future]);
    expect(overlay).toEqual({ spot: grid.ltp, prevClose: grid.close });
    expect(overlay.prevClose).toBe(150000);
  });

  it('anchor future not held: overlay equals the grid, on the quote close', () => {
    const { grid, overlay } = both([option]);
    expect(overlay).toEqual({ spot: grid.ltp, prevClose: grid.close });
    expect(overlay.prevClose).toBe(148000);
  });

  it('a strategy anchor other than the grid contract keeps its own contract\'s basis', () => {
    const grid = { ltp: 151500, close: 150000, resolvedTs: 'GOLD26FEBFUT' };
    const rows = [future, { symbol: 'GOLD26APRFUT', prev_close: 152000 }];
    const args = { grid, anchor: 'GOLD26APRFUT', anchorSpot: 153000, anchorQuoteClose: 149000 };
    expect(resolvePayoffBasis({ ...args, rows })).toEqual({ spot: 153000, prevClose: 152000 });
    expect(resolvePayoffBasis({ ...args, rows: [future] })).toEqual({ spot: 153000, prevClose: 149000 });
  });

  it('same contract: a price with no close in the grids gets no close in the overlay', () => {
    const grid = { ltp: 151500, close: null, resolvedTs: 'GOLD26FEBFUT' };
    expect(resolvePayoffBasis({ grid, anchor: 'GOLD26FEBFUT', stratClose: 146000 })).toEqual({ spot: 151500, prevClose: null });
    expect(resolvePayoffBasis({ grid: { ...grid, ltp: null }, anchor: 'GOLD26FEBFUT', stratClose: 146000 }))
      .toEqual({ spot: null, prevClose: 146000 });
  });

  it('returns nulls, never zeros, when nothing is known', () => {
    expect(resolvePayoffBasis({ grid: null, anchor: '', rows: [] })).toEqual({ spot: null, prevClose: null });
  });
});
