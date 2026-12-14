/**
 * currencyStore.test.js — Vitest coverage for the navbar currency
 * selector (currencyStore.svelte.js + its pure core, currencyMath.js).
 *
 * `currencyStore.svelte.js` has top-level `$state(...)` calls, so it
 * cannot be imported directly in this project's Vitest harness — there
 * is no Svelte compiler plugin wired into vitest.config.js
 * (`environment: 'node'`). This is a pre-existing, documented
 * constraint (see marketDataStoresMeta.test.js / portfolioStore.test.js's
 * own doc comments). Two-part coverage instead, same pattern those files
 * already use:
 *  1. Direct unit tests against `currencyMath.js` — the pure conversion
 *     core, with zero rune usage, that currencyStore.svelte.js wraps.
 *     This exercises the real math, not a hand-copied mirror.
 *  2. A source-scan (Vite `?raw` import) confirming the real shipped
 *     `currencyStore.svelte.js` singleton actually DELEGATES its
 *     `setRegion`/`convertFromInr` methods to the tested pure
 *     functions, rather than re-implementing the logic a second time
 *     (the exact drift this pattern exists to catch).
 *
 * 2026-12-14 rename (was `country`/`Country`/`COUNTRY_CURRENCY`/
 * `DEFAULT_COUNTRY`/`setCountry`) — see currencyMath.js's own doc
 * comment for the full rationale. Naming-only; every value asserted below
 * (ISO-2 codes, currency codes/symbols, conversion math) is unchanged.
 *
 * Five quality dimensions:
 *  1. SSOT   — the wiring scan reads the real shipped file, not a copy;
 *              math tests exercise the actual function the store calls
 *  2. Perf   — pure functions, no I/O, no timers
 *  3. Stale  — regression-guards both directions (INR pass-through AND
 *              USD conversion) plus the null-rate branch independently
 *  4. Reuse  — confirms the store delegates to currencyMath.js instead
 *              of a second, drift-prone copy of the same math
 *  5. UX     — null-rate handling is exactly what moneyFmt.js's "rate
 *              unavailable" marker depends on; getting this wrong would
 *              either hide a stale rate or silently show a wrong number
 */

import { describe, it, expect } from 'vitest';
import {
  CURRENCY_REGIONS,
  DEFAULT_CURRENCY_REGION,
  isValidCurrencyRegion,
  currencyForRegion,
  convertFromInrPure,
} from '$lib/data/currencyMath.js';
import storeSrc from '$lib/data/currencyStore.svelte.js?raw';

// ── CURRENCY_REGIONS / isValidCurrencyRegion / currencyForRegion ────────

describe('CURRENCY_REGIONS', () => {
  it('defaults to IN -> INR / ₹', () => {
    expect(DEFAULT_CURRENCY_REGION).toBe('IN');
    expect(CURRENCY_REGIONS.IN).toEqual({ code: 'INR', symbol: '₹' });
  });

  it('offers US -> USD / $', () => {
    expect(CURRENCY_REGIONS.US).toEqual({ code: 'USD', symbol: '$' });
  });

  // 2026-12 — operator: "rupee, dollar, pounds, euro, uae dirham" (5
  // currencies total). GB/EU/AE added alongside the pre-existing IN/US.
  it('offers GB -> GBP / £', () => {
    expect(CURRENCY_REGIONS.GB).toEqual({ code: 'GBP', symbol: '£' });
  });

  it('offers EU -> EUR / € (pseudo-country-code, not a real ISO-3166 entry)', () => {
    expect(CURRENCY_REGIONS.EU).toEqual({ code: 'EUR', symbol: '€' });
  });

  // AED's `symbol` equals its `code` ("AED" plain text) — the real
  // U+20C3 UAE DIRHAM SIGN (Unicode 18.0, Sept 2026) has no reliable
  // cross-device font support yet. A circled-letter placeholder ("Ⓓ")
  // was tried first and REVERTED (2026-12-11) after a real mobile
  // device substituted a different, color-fixed font for that glyph —
  // plain ASCII has zero font-substitution risk. Pinned here so a
  // future swap to U+20C3 (once device support is confirmed consistent)
  // is a conscious, visible diff.
  it('offers AE -> AED / AED (symbol equals code — no placeholder glyph)', () => {
    expect(CURRENCY_REGIONS.AE).toEqual({ code: 'AED', symbol: 'AED' });
  });

  it('has exactly 5 currencies — IN, US, GB, EU, AE', () => {
    expect(Object.keys(CURRENCY_REGIONS).sort()).toEqual(['AE', 'EU', 'GB', 'IN', 'US']);
  });
});

describe('isValidCurrencyRegion', () => {
  it('accepts every key of CURRENCY_REGIONS', () => {
    for (const k of Object.keys(CURRENCY_REGIONS)) {
      expect(isValidCurrencyRegion(k)).toBe(true);
    }
  });

  it('rejects an unknown region code', () => {
    expect(isValidCurrencyRegion('XX')).toBe(false);
    expect(isValidCurrencyRegion('')).toBe(false);
  });

  it('rejects non-string input (corrupt localStorage defence)', () => {
    expect(isValidCurrencyRegion(null)).toBe(false);
    expect(isValidCurrencyRegion(undefined)).toBe(false);
    expect(isValidCurrencyRegion(42)).toBe(false);
    expect(isValidCurrencyRegion({})).toBe(false);
  });
});

describe('currencyForRegion', () => {
  it('resolves a known region to its currency', () => {
    expect(currencyForRegion('US')).toEqual({ code: 'USD', symbol: '$' });
  });

  it('falls back to the default currency for an unknown region', () => {
    expect(currencyForRegion('XX')).toEqual(CURRENCY_REGIONS[DEFAULT_CURRENCY_REGION]);
  });
});

// ── convertFromInrPure — the math both the store and moneyFmt.js rely on ─

describe('convertFromInrPure — IN (default) pass-through', () => {
  it('returns the SAME number unconverted for the default region', () => {
    expect(convertFromInrPure(1000, 'IN', null)).toBe(1000);
    expect(convertFromInrPure(1000, 'IN', { USD: 0.012 })).toBe(1000);
  });

  it('passes through zero and negative values unconverted', () => {
    expect(convertFromInrPure(0, 'IN', null)).toBe(0);
    expect(convertFromInrPure(-500, 'IN', null)).toBe(-500);
  });
});

describe('convertFromInrPure — switched currency, rate available', () => {
  it('multiplies by the cached rate (1 INR = X <code> convention)', () => {
    // 1 INR = 0.012 USD -> ₹1000 = $12
    expect(convertFromInrPure(1000, 'US', { USD: 0.012 })).toBeCloseTo(12, 10);
  });

  it('converts a negative value correctly (sign preserved)', () => {
    expect(convertFromInrPure(-1000, 'US', { USD: 0.012 })).toBeCloseTo(-12, 10);
  });

  it('converts zero to zero', () => {
    expect(convertFromInrPure(0, 'US', { USD: 0.012 })).toBe(0);
  });
});

describe('convertFromInrPure — null-rate handling (never a silent INR fallback)', () => {
  it('returns null when switched and the rate table has no entry for the code', () => {
    expect(convertFromInrPure(1000, 'US', { EUR: 0.011 })).toBeNull();
  });

  it('returns null when switched and rates is null (genuine fetch failure)', () => {
    expect(convertFromInrPure(1000, 'US', null)).toBeNull();
  });

  it('returns null when switched and rates is undefined', () => {
    expect(convertFromInrPure(1000, 'US', undefined)).toBeNull();
  });

  it('returns null when the cached rate is non-finite (corrupt payload defence)', () => {
    expect(convertFromInrPure(1000, 'US', { USD: NaN })).toBeNull();
    expect(convertFromInrPure(1000, 'US', { USD: Infinity })).toBeNull();
  });
});

describe('convertFromInrPure — input guards', () => {
  it('returns null for a null/undefined input value regardless of region', () => {
    expect(convertFromInrPure(null, 'IN', null)).toBeNull();
    expect(convertFromInrPure(undefined, 'US', { USD: 0.012 })).toBeNull();
  });

  it('returns null for a non-finite input value', () => {
    expect(convertFromInrPure(NaN, 'IN', null)).toBeNull();
    expect(convertFromInrPure(Infinity, 'US', { USD: 0.012 })).toBeNull();
  });
});

// ── Wiring scan — the real singleton delegates to the pure core ─────────

describe('currencyStore.svelte.js — delegates to currencyMath.js (SSOT)', () => {
  it('imports the pure helpers from currencyMath.js rather than redefining them', () => {
    expect(storeSrc).toMatch(/from ['"]\$lib\/data\/currencyMath\.js['"]/);
    expect(storeSrc).toMatch(/isValidCurrencyRegion/);
    expect(storeSrc).toMatch(/convertFromInrPure/);
    expect(storeSrc).toMatch(/currencyForRegion/);
  });

  it('re-exports CURRENCY_REGIONS so consumers can import it from either module', () => {
    expect(storeSrc).toMatch(/export\s*\{\s*CURRENCY_REGIONS\s*\}/);
  });

  it("setRegion delegates validation to isValidCurrencyRegion, never a re-implemented check", () => {
    const fn = storeSrc.match(/setRegion\([^)]*\)\s*\{[^}]*\}/s)?.[0] ?? '';
    expect(fn).not.toBe('');
    expect(fn).toMatch(/isValidCurrencyRegion\(v\)/);
  });

  it('convertFromInr delegates to convertFromInrPure with the live region + rates', () => {
    const fn = storeSrc.match(/convertFromInr\([^)]*\)\s*\{[^}]*\}/s)?.[0] ?? '';
    expect(fn).not.toBe('');
    expect(fn).toMatch(/convertFromInrPure\(/);
  });

  it('setRegion bumps version so grid-owning components can force a refreshCells pass', () => {
    const fn = storeSrc.match(/setRegion\([^)]*\)\s*\{[^}]*\}/s)?.[0] ?? '';
    expect(fn).toMatch(/_version\s*\+=\s*1/);
  });

  it('persists the region via writeChartPref/readChartPref (the project\'s .svelte.js persistence idiom)', () => {
    expect(storeSrc).toMatch(/readChartPref\(/);
    expect(storeSrc).toMatch(/writeChartPref\(/);
  });

  it('init() uses visibleInterval (pause-while-hidden), never a bare setInterval', () => {
    expect(storeSrc).toMatch(/visibleInterval\(/);
    expect(storeSrc).not.toMatch(/\bsetInterval\(/);
  });

  // 2026-12-11 fix — init() guarded on `_pollTeardown` (set only AFTER
  // the first `await _fetchRates()` resolves) let two concurrent init()
  // calls both pass the guard and both set up their own `visibleInterval`,
  // leaking one. The guard must be a flag set SYNCHRONOUSLY, before the
  // first `await` inside init()'s own body, so a concurrent second call
  // bails before its own fetch ever starts.
  it("init() sets its reentrancy guard synchronously, before its own first await", () => {
    const fn = storeSrc.match(/async init\(\)\s*\{[^}]*\}/s)?.[0] ?? '';
    expect(fn).not.toBe('');
    const guardIdx = fn.search(/_initStarted\s*=\s*true/);
    const awaitIdx = fn.search(/await\s+_fetchRates/);
    expect(guardIdx).toBeGreaterThan(-1);
    expect(awaitIdx).toBeGreaterThan(-1);
    expect(guardIdx).toBeLessThan(awaitIdx);
  });

  it('init() no longer guards on _pollTeardown alone (the race this fix closes)', () => {
    const fn = storeSrc.match(/async init\(\)\s*\{[^}]*\}/s)?.[0] ?? '';
    expect(fn).not.toMatch(/if\s*\(\s*_pollTeardown\s*\)\s*return/);
  });

  // 2026-12-14 rename regression guard — the old `country` vocabulary
  // must not resurface in the shipped source (comments referencing the
  // historical name are fine; the LIVE identifiers must not be).
  it('no longer exposes country/setCountry/COUNTRY_CURRENCY/DEFAULT_COUNTRY as live identifiers', () => {
    expect(storeSrc).not.toMatch(/get country\(\)/);
    expect(storeSrc).not.toMatch(/setCountry\(/);
    expect(storeSrc).not.toMatch(/\bCOUNTRY_CURRENCY\b/);
    expect(storeSrc).not.toMatch(/\bDEFAULT_COUNTRY\b/);
    expect(storeSrc).not.toMatch(/\bisValidCountry\b/);
    expect(storeSrc).not.toMatch(/\bcurrencyForCountry\b/);
  });

  it('the persisted localStorage key text is UNCHANGED (stored user data, not vocabulary)', () => {
    expect(storeSrc).toMatch(/'rbq\.cache\.currency-country\.v1'/);
  });
});
