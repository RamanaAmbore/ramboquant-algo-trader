/**
 * instrumentsSearchByPrefix.test.js — 2026-12 perf fix regression coverage.
 *
 * `searchByPrefix()` used to linearly scan the full `_byTradingsymbol` Map
 * (~133k+ rows post the BFO/BCD/NCO exchange-registry widening) on every
 * keystroke, checking `sym.startsWith(p)` against every entry. Fixed to
 * binary-search the existing sorted index (`_tradingsymbolsSorted`/
 * `_symOrder`) for the matching range, then reconstruct original Map
 * ARRIVAL order for just that (small) subset before bucketing — so the
 * early-break-at-`cap` behaviour visits candidates in the EXACT SAME order
 * the old linear scan did.
 *
 * Critical correctness point (caught in review before shipping): a prefix
 * like "RELIANCE" can have FAR more than `cap` (= limit*3) matches in a
 * real book (hundreds of option strikes). In code-unit order,
 * "RELIANCE26DEC1500CE" sorts BEFORE "RELIANCE26DECFUT" (digit '1' < letter
 * 'F'), so a naive "take the first `cap` matches alphabetically" approach
 * would silently drop the futures contract from the results whenever there
 * are enough option strikes ahead of it alphabetically — violating the
 * operator's 2026-07-03 bucket-order spec (virtual root → futures →
 * equity/ETF → options) even though the FUT row was the SECOND item in the
 * real (arrival-order) instruments feed. This suite's "over-cap" case
 * reproduces exactly that shape and proves the fix still surfaces the FUT
 * row.
 *
 * Five quality dimensions:
 *  1. SSOT   — calls the real, exported `_buildIndexes()` and `searchByPrefix()`
 *              (never a hand-copied mirror of the fixed code path); `_items`
 *              is seeded directly so `loadInstruments()` returns synchronously
 *              with no IndexedDB/network I/O.
 *  2. Perf   — the whole point of the fix: binary search + arrival-order
 *              reconstruction over a (small) matching subset, not a full
 *              linear scan; proven correct here so the perf win can ship.
 *  3. Stale  — regression-guards the exact over-cap/arrival-order shape
 *              that a naive alphabetical-only rewrite would have broken.
 *  4. Reuse  — the oracle reproduces the OLD shipped algorithm verbatim
 *              (dedup rule, bucket classification, cap early-break,
 *              fut-by-expiry sort, final slice) over its own independently
 *              built Map, so this is a genuine before/after comparison.
 *  5. UX     — bucket order is the operator-specified autocomplete contract
 *              (virtual root → futures → equity/ETF → options); getting
 *              this wrong silently reorders or drops real search results.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { _buildIndexes, searchByPrefix } from '$lib/data/instruments.js';
import { getVirtualRoots } from '$lib/data/rootOf.js';

/** @param {{s: string, e: string, t?: string, ls?: number, ts?: number, u?: string, x?: string, k?: number}} overrides */
function mkInst(overrides) {
  return {
    s: overrides.s,
    e: overrides.e,
    t: overrides.t ?? 'EQ',
    ls: overrides.ls ?? 1,
    ts: overrides.ts ?? 0.05,
    u: overrides.u,
    x: overrides.x,
    k: overrides.k,
  };
}

/**
 * Verbatim reproduction of `searchByPrefix()`'s OLD (pre-2026-12 perf fix)
 * linear-scan implementation, operating over its OWN freshly-built
 * first-write-wins Map built directly from `items` — independent of the
 * shipped `_buildIndexes`/`_prefixMatch`/`_matchingArrivalIndices`
 * internals, so this is a real before/after comparison, not a tautology.
 */
function oracleSearchByPrefix(items, prefix, limit, virtualRoots) {
  const byTradingsymbol = new Map();
  for (const it of items) {
    if (!byTradingsymbol.has(it.s)) byTradingsymbol.set(it.s, it);
  }
  const p = String(prefix || '').toUpperCase();
  if (!p) return [];
  const virt = virtualRoots.filter((v) => v.s.startsWith(p));
  const buckets = { eq: [], fut: [], ct: [] };
  const cap = limit * 3;
  for (const [sym, inst] of byTradingsymbol) {
    if (!sym.startsWith(p)) continue;
    const bucket = inst.t === 'EQ' || inst.t === '' ? 'eq' : inst.t === 'FUT' ? 'fut' : 'ct';
    buckets[bucket].push(inst);
    if (buckets.eq.length + buckets.fut.length + buckets.ct.length >= cap) break;
  }
  buckets.fut.sort((a, b) => (a.x || '').localeCompare(b.x || ''));
  return [...virt, ...buckets.fut, ...buckets.eq, ...buckets.ct].slice(0, limit);
}

/** Builds a "Kite-like" fixture: RELIANCE EQ, RELIANCE FUT, then N options,
 *  deliberately NOT in alphabetical order (grouped by instrument kind, the
 *  way a real exchange-segment-grouped master dump arrives) — arrival order
 *  here is EQ → FUT → options (40 of them), so cap=36 (limit 12 × 3) hits
 *  partway through the options, after both the EQ and FUT rows. */
function buildRelianceOverCapFixture() {
  const items = [];
  items.push(mkInst({ s: 'RELIANCE', e: 'NSE', t: 'EQ' }));
  items.push(mkInst({ s: 'RELIANCE26DECFUT', e: 'NFO', t: 'FUT', u: 'RELIANCE', x: '2026-12-31' }));
  for (let i = 0; i < 20; i++) {
    const strike = 1200 + i * 10;
    items.push(mkInst({ s: `RELIANCE26DEC${strike}CE`, e: 'NFO', t: 'CE', u: 'RELIANCE', x: '2026-12-31', k: strike }));
    items.push(mkInst({ s: `RELIANCE26DEC${strike}PE`, e: 'NFO', t: 'PE', u: 'RELIANCE', x: '2026-12-31', k: strike }));
  }
  return items; // 1 EQ + 1 FUT + 40 options = 42 matches for prefix "RELIANCE"
}

describe('searchByPrefix — perf fix parity (binary search + arrival-order reconstruction vs old linear scan)', () => {
  beforeEach(() => {
    // Each test calls _buildIndexes() itself before reading — no explicit
    // teardown needed since the module-level cache is fully overwritten.
  });

  it('over-cap prefix: FUT row survives even though 40 option strikes exist, many sorting before it alphabetically', async () => {
    const items = buildRelianceOverCapFixture();
    _buildIndexes(items);
    const limit = 12;
    const virtualRoots = [...getVirtualRoots('MCX'), ...getVirtualRoots('CDS')];
    const expected = oracleSearchByPrefix(items, 'RELIANCE', limit, virtualRoots);
    const actual = await searchByPrefix('RELIANCE', limit);

    expect(actual).toEqual(expected);
    // Sanity: the FUT row is genuinely present (not merely "equal to a
    // degenerate empty expectation") — this is the regression this test
    // exists to catch.
    expect(actual.some((r) => r.t === 'FUT' && r.s === 'RELIANCE26DECFUT')).toBe(true);
    expect(expected.some((r) => r.t === 'FUT' && r.s === 'RELIANCE26DECFUT')).toBe(true);
  });

  it('under-cap prefix: every real match returned, byte-identical order to the old scan', async () => {
    const items = [
      mkInst({ s: 'INFY', e: 'NSE', t: 'EQ' }),
      mkInst({ s: 'INFY26DECFUT', e: 'NFO', t: 'FUT', u: 'INFY', x: '2026-12-31' }),
      mkInst({ s: 'INFY26DEC1500CE', e: 'NFO', t: 'CE', u: 'INFY', x: '2026-12-31', k: 1500 }),
      mkInst({ s: 'INFY26DEC1500PE', e: 'NFO', t: 'PE', u: 'INFY', x: '2026-12-31', k: 1500 }),
      // Unrelated symbol — must never appear in "INFY" results.
      mkInst({ s: 'INDIGO', e: 'NSE', t: 'EQ' }),
    ];
    _buildIndexes(items);
    const limit = 12;
    const virtualRoots = [...getVirtualRoots('MCX'), ...getVirtualRoots('CDS')];
    const expected = oracleSearchByPrefix(items, 'INFY', limit, virtualRoots);
    const actual = await searchByPrefix('INFY', limit);

    expect(actual).toEqual(expected);
    expect(actual).toHaveLength(4); // EQ + FUT + CE + PE, INDIGO excluded
  });

  it('zero-match prefix returns an empty array, matching the oracle', async () => {
    const items = [mkInst({ s: 'RELIANCE', e: 'NSE', t: 'EQ' })];
    _buildIndexes(items);
    const virtualRoots = [...getVirtualRoots('MCX'), ...getVirtualRoots('CDS')];
    const expected = oracleSearchByPrefix(items, 'ZZZNOPE', 12, virtualRoots);
    const actual = await searchByPrefix('ZZZNOPE', 12);
    expect(actual).toEqual(expected);
    expect(actual).toEqual([]);
  });

  it('empty prefix returns an empty array (unchanged short-circuit)', async () => {
    const items = [mkInst({ s: 'RELIANCE', e: 'NSE', t: 'EQ' })];
    _buildIndexes(items);
    expect(await searchByPrefix('', 12)).toEqual([]);
  });

  it('lowercase prefix matches identically to the uppercase form', async () => {
    const items = buildRelianceOverCapFixture();
    _buildIndexes(items);
    const limit = 12;
    const lower = await searchByPrefix('reliance', limit);
    const upper = await searchByPrefix('RELIANCE', limit);
    expect(lower).toEqual(upper);
  });

  it('a prefix matching a seeded virtual root puts the virtual root first, matching the oracle', async () => {
    // The fixture future expires 29 Dec 2026; an expired one seeds no virtual root.
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-01T05:30:00Z'));
    const items = [
      // MCX future with underlying GOLD — seeds the MCX virtual-root map
      // via seedRootMapFromInstruments() (called inside _buildIndexes).
      mkInst({ s: 'GOLD26DECFUT', e: 'MCX', t: 'FUT', u: 'GOLD', x: '2026-12-29' }),
      mkInst({ s: 'GOLD26DEC80000CE', e: 'MCX', t: 'CE', u: 'GOLD', x: '2026-12-29', k: 80000 }),
    ];
    _buildIndexes(items);
    const limit = 12;
    const virtualRoots = [...getVirtualRoots('MCX'), ...getVirtualRoots('CDS')];
    const expected = oracleSearchByPrefix(items, 'GOLD', limit, virtualRoots);
    const actual = await searchByPrefix('GOLD', limit);

    expect(actual).toEqual(expected);
    expect(actual[0]).toMatchObject({ s: 'GOLD', virtual: true });
    vi.useRealTimers();
  });
});
