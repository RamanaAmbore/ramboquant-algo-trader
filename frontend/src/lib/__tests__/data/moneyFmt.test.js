/**
 * moneyFmt.test.js — Vitest coverage for the currency-aware money
 * formatters (moneyFmt/moneyCompact/moneyFmtGrid).
 *
 * moneyFmt.js is a plain (non-runes) module, but it imports
 * currencyStore.svelte.js, which has top-level `$state(...)` calls and
 * therefore cannot be evaluated in this project's Vitest harness (no
 * Svelte compiler plugin — see currencyStore.test.js's own doc comment
 * for the full explanation). `vi.mock` intercepts that import BEFORE
 * moneyFmt.js is loaded, so the real runes file is never evaluated; the
 * mock object's fields are mutated per-test to drive moneyFmt's
 * behaviour, giving full-fidelity coverage of the REAL moneyFmt.js
 * functions (not a hand-copied mirror).
 *
 * Five quality dimensions:
 *  1. SSOT   — imports and tests the real, shipped moneyFmt.js exports
 *  2. Perf   — pure functions, no I/O
 *  3. Stale  — INR default, USD conversion, and null-rate are each their
 *              own describe block so a future regression in any one
 *              path fails independently
 *  4. Reuse  — asserts moneyFmt's output is built FROM aggFmt/aggCompact
 *              (decimal/K-L-C rules), not a reimplementation that could
 *              silently drift from format.js's own rules
 *  5. UX     — null-rate marker ('*') is asserted literally, since a
 *              silently-wrong number in the wrong currency is the exact
 *              real-money risk this formatter exists to prevent
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';

// Hoisted so the vi.mock factory below (itself hoisted to the top of the
// file by Vitest) can safely reference it — see Vitest's own docs on
// why a bare `const` declared after vi.mock cannot be read from inside
// the mock factory.
// `region` (renamed 2026-12-14, was `country` — see currencyMath.js's doc
// comment). Not read by moneyFmt.js itself (only `.symbol`/
// `.convertFromInr` are), but kept here for shape-fidelity with the real
// currencyStore singleton's own public API.
const { _mockCurrency } = vi.hoisted(() => ({
  _mockCurrency: {
    region: 'IN',
    symbol: '₹',
    convertFromInr: (v) => v,
  },
}));

vi.mock('$lib/data/currencyStore.svelte.js', () => ({
  currencyStore: _mockCurrency,
}));

import { moneyFmt, moneyCompact, moneyFmtGrid } from '$lib/data/moneyFmt.js';
import { aggFmt, aggCompact } from '$lib/format.js';

beforeEach(() => {
  _mockCurrency.region = 'IN';
  _mockCurrency.symbol = '₹';
  _mockCurrency.convertFromInr = (v) => v;
});

// ── Null / non-finite guards — same '—' contract as aggFmt/aggCompact ───

describe('moneyFmt / moneyCompact — null and non-finite guards', () => {
  it('moneyFmt(null) -> "—"', () => { expect(moneyFmt(null)).toBe('—'); });
  it('moneyFmt(undefined) -> "—"', () => { expect(moneyFmt(undefined)).toBe('—'); });
  it('moneyFmt(NaN) -> "—"', () => { expect(moneyFmt(NaN)).toBe('—'); });
  it('moneyFmt(Infinity) -> "—"', () => { expect(moneyFmt(Infinity)).toBe('—'); });
  it('moneyCompact(null) -> "—"', () => { expect(moneyCompact(null)).toBe('—'); });
  it('moneyCompact(NaN) -> "—"', () => { expect(moneyCompact(NaN)).toBe('—'); });
});

// ── INR default — symbol prepended, decimal/K-L-C rules match format.js ─

describe('moneyFmt — INR default (no conversion)', () => {
  it('prepends ₹ and matches aggFmt\'s own decimal rule on the magnitude', () => {
    expect(moneyFmt(1234)).toBe(`₹${aggFmt(1234)}`);
    expect(moneyFmt(42.5)).toBe(`₹${aggFmt(42.5)}`); // |v|<100 -> 2dp rule
  });

  it('places the minus sign BEFORE the ₹ symbol (accounting convention)', () => {
    expect(moneyFmt(-1234)).toBe(`-₹${aggFmt(1234)}`);
  });

  it('signed=true prepends + for a positive value, not for zero', () => {
    expect(moneyFmt(500, { signed: true })).toBe(`+₹${aggFmt(500)}`);
    expect(moneyFmt(0, { signed: true })).toBe(`₹${aggFmt(0)}`);
  });
});

describe('moneyCompact — INR default (K/L/C rules reused from aggCompact)', () => {
  it('matches aggCompact\'s own compacting on the magnitude', () => {
    expect(moneyCompact(1_234_567)).toBe(`₹${aggCompact(1_234_567)}`);
    expect(moneyCompact(45_000)).toBe(`₹${aggCompact(45_000)}`);
  });

  it('places the minus sign BEFORE the ₹ symbol, matching inrCompact\'s convention', () => {
    expect(moneyCompact(-45_000)).toBe(`-₹${aggCompact(45_000)}`);
  });

  it('aggCompact never sees a negative number (sign is pulled out first)', () => {
    // If moneyCompact passed the raw negative straight through, aggCompact's
    // own K/L/C branch would embed a SECOND minus sign (e.g. "-45K"),
    // landing it after the currency symbol instead of before.
    const out = moneyCompact(-45_000);
    expect(out.indexOf('-')).toBe(0);
    expect(out.slice(1)).not.toMatch(/-/);
  });

  it('spaced option inserts a space only above the compacting threshold', () => {
    expect(moneyCompact(45_000, { spaced: true })).toBe(`₹ ${aggCompact(45_000)}`);
    expect(moneyCompact(500, { spaced: true })).toBe(`₹${aggCompact(500)}`);
  });
});

// ── USD conversion — symbol swap + rate applied before formatting ──────

describe('moneyFmt / moneyCompact — USD conversion', () => {
  beforeEach(() => {
    _mockCurrency.region = 'US';
    _mockCurrency.symbol = '$';
    _mockCurrency.convertFromInr = (v) => v * 0.012; // fake 1 INR = 0.012 USD
  });

  it('moneyFmt converts via convertFromInr and prepends the new symbol', () => {
    expect(moneyFmt(1000)).toBe(`$${aggFmt(12)}`);
  });

  it('moneyCompact converts via convertFromInr and prepends the new symbol', () => {
    expect(moneyCompact(1_000_000)).toBe(`$${aggCompact(12_000)}`);
  });

  it('negative converted values keep the minus BEFORE the new symbol', () => {
    _mockCurrency.convertFromInr = (v) => v * 0.012;
    expect(moneyFmt(-1000)).toBe(`-$${aggFmt(12)}`);
  });

  it('switching back to INR (region IN, identity convertFromInr) restores the original ₹ output exactly', () => {
    expect(moneyFmt(1000)).toBe(`$${aggFmt(12)}`);
    // Switch back
    _mockCurrency.region = 'IN';
    _mockCurrency.symbol = '₹';
    _mockCurrency.convertFromInr = (v) => v;
    expect(moneyFmt(1000)).toBe(`₹${aggFmt(1000)}`);
  });
});

// ── Null-rate handling — raw INR value with an explicit marker ─────────

describe('moneyFmt / moneyCompact — null-rate handling (never a silently-wrong number)', () => {
  beforeEach(() => {
    _mockCurrency.region = 'US';
    _mockCurrency.symbol = '$';
    _mockCurrency.convertFromInr = () => null; // rate unavailable
  });

  it('moneyFmt renders the raw ₹ value with a trailing "*" marker, never the $ symbol', () => {
    const out = moneyFmt(1234);
    expect(out).toBe(`₹${aggFmt(1234)}*`);
    expect(out).not.toContain('$');
  });

  it('moneyCompact renders the raw ₹ value with a trailing "*" marker, never the $ symbol', () => {
    const out = moneyCompact(1_234_567);
    expect(out).toBe(`₹${aggCompact(1_234_567)}*`);
    expect(out).not.toContain('$');
  });

  it('negative value keeps the minus before ₹, marker stays at the end', () => {
    expect(moneyFmt(-1234)).toBe(`-₹${aggFmt(1234)}*`);
  });
});

// ── moneyFmtGrid — ag-Grid valueFormatter shape, null -> '' (not '—') ──

describe('moneyFmtGrid — ag-Grid valueFormatter contract', () => {
  it('value == null -> empty string (matches aggFmtGrid\'s own convention)', () => {
    expect(moneyFmtGrid({ value: null })).toBe('');
    expect(moneyFmtGrid({ value: undefined })).toBe('');
  });

  it('a present value renders via moneyCompact', () => {
    expect(moneyFmtGrid({ value: 1234 })).toBe(moneyCompact(1234));
  });

  it('NaN is a PRESENT (non-null) value — renders moneyCompact\'s own "—" (not "")', () => {
    // value == null is false for NaN, so moneyFmtGrid delegates to
    // moneyCompact, which itself returns '—' for a non-finite value.
    expect(moneyFmtGrid({ value: NaN })).toBe('—');
  });
});

describe('moneyCompact — bare (symbol-free, still currency-aware)', () => {
  it('INR default is byte-identical to aggCompact (signed value included)', () => {
    for (const v of [0, 950, 12345, -45000, 123456, 25_000_000]) {
      expect(moneyCompact(v, { bare: true })).toBe(aggCompact(v));
    }
  });
  it('converts before compacting and never prefixes a symbol', () => {
    _mockCurrency.symbol = '$';
    _mockCurrency.convertFromInr = (v) => v / 100;
    expect(moneyCompact(1_000_000, { bare: true })).toBe(aggCompact(10_000));
  });
  it('null rate -> raw INR compact with the * marker', () => {
    _mockCurrency.convertFromInr = () => null;
    expect(moneyCompact(12345, { bare: true })).toBe(`${aggCompact(12345)}*`);
  });
});
