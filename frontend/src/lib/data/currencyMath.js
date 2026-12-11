/**
 * currencyMath.js — pure, rune-free currency conversion helpers shared by
 * `currencyStore.svelte.js` (the reactive navbar currency-selector
 * singleton) and this module's own direct Vitest coverage.
 *
 * Split out of currencyStore.svelte.js deliberately: that file has
 * top-level `$state(...)` calls, so nothing can be imported from it
 * directly in this project's Vitest harness — there is no Svelte
 * compiler plugin wired into vitest.config.js (`environment: 'node'`,
 * no `@sveltejs/vite-plugin-svelte`). This is a pre-existing, documented
 * constraint (see marketDataStoresMeta.test.js / portfolioStore.test.js's
 * own doc comments: ".svelte.js [...] cannot be imported directly into
 * Vitest (no Svelte compiler)"). Keeping the pure math here, with zero
 * rune usage, makes it directly unit-testable; currencyStore.svelte.js
 * imports and wraps it, and re-exports `COUNTRY_CURRENCY` so a consumer
 * importing from currencyStore.svelte.js (the documented public entry
 * point) sees the exact same map.
 *
 * Reuses the country-code vocabulary already established for the
 * country-code backlog plan (`VisitorLog.country` / future
 * `BrokerAccount.country`, default "IN") rather than introducing a
 * separate "currency" identity concept.
 */

/** Default / fallback ISO-2 country when none is persisted or the
 *  persisted value is unrecognised. */
export const DEFAULT_COUNTRY = 'IN';

/**
 * ISO-2 country -> displayed currency. `EU` is not a real ISO-3166
 * country but is the established pseudo-code for "Euro" (same
 * convention as the `.eu` TLD / EU VAT numbers) — this map keys by
 * "which currency to show", not legal residency, so it's the right fit
 * here. A further currency is a frontend-only addition (add a row here
 * + the navbar dropdown picks it up automatically via
 * `Object.keys(COUNTRY_CURRENCY)`).
 *
 * `AE` (UAE Dirham) — the REAL official glyph is U+20C3 "UAE DIRHAM
 * SIGN", standardized in Unicode 18.0 (September 2026), but font/OS/
 * keyboard support is still rolling out this soon after release; using
 * it today risks a missing-glyph "tofu" box on a lot of real devices.
 * `Ⓓ` (U+24B9, Circled Latin Capital D) was tried as a placeholder
 * first, but was REVERTED (2026-12-11, operator: "on mobile the color
 * coding for currency dropdown looks different from desktop") — a real
 * mobile device substituted a different font for that Enclosed-
 * Alphanumerics-block glyph than desktop did, and the substitute
 * rendered in a fixed color that ignored the CSS `color` (the exact
 * cross-platform risk this block's own history couldn't rule out in
 * advance). Plain ASCII text `"AED"` has zero font-substitution risk on
 * any device — `symbol === code` here, and every consumer (the navbar
 * trigger, the dropdown list) already has a dedup guard for exactly
 * this case so it renders once, never "AED AED". Swap for U+20C3 once
 * mainstream device support matures and is confirmed font-consistent.
 */
export const COUNTRY_CURRENCY = {
  IN: { code: 'INR', symbol: '₹' },
  US: { code: 'USD', symbol: '$' },
  GB: { code: 'GBP', symbol: '£' },
  EU: { code: 'EUR', symbol: '€' },
  AE: { code: 'AED', symbol: 'AED' },
};

/**
 * @param {unknown} v
 * @returns {boolean} true when `v` is a recognised ISO-2 key of COUNTRY_CURRENCY
 */
export function isValidCountry(v) {
  return typeof v === 'string' && Object.prototype.hasOwnProperty.call(COUNTRY_CURRENCY, v);
}

/**
 * @param {string} country
 * @returns {{code: string, symbol: string}} the currency for `country`,
 *   falling back to DEFAULT_COUNTRY's currency for an unrecognised code
 */
export function currencyForCountry(country) {
  return COUNTRY_CURRENCY[country] ?? COUNTRY_CURRENCY[DEFAULT_COUNTRY];
}

/**
 * Pure conversion core (no runes, no store reads) — the single place the
 * INR -> selected-currency math lives.
 *
 * - Returns the SAME number unconverted when `country` is the default
 *   ('IN') — INR values are never "converted" to themselves.
 * - Returns `null` — never a silent INR fallback — when `country` is a
 *   genuinely-switched, non-default currency with no resolvable rate in
 *   `rates`. The caller (a formatter) decides how to render that: show
 *   the raw INR value with an explicit "rate unavailable" marker, never
 *   guess at a number.
 * - Returns `null` for a null/undefined/non-finite `valueInInr` — there
 *   is nothing to convert.
 *
 * Direction: `GET /api/meta/fx-rates` returns rates shaped as
 * "1 INR = X <code>" (`{base: "INR", rates: {"USD": <rate>, ...}}`), so
 * converting FROM INR TO the selected currency multiplies by the cached
 * rate for that currency's code.
 *
 * @param {number|null|undefined} valueInInr
 * @param {string} country - ISO-2 country code (selected display country)
 * @param {Record<string, number>|null|undefined} rates - `{code: rate}` table from the fx-rates endpoint
 * @returns {number|null}
 */
export function convertFromInrPure(valueInInr, country, rates) {
  if (valueInInr == null || !Number.isFinite(Number(valueInInr))) return null;
  const n = Number(valueInInr);
  if (country === DEFAULT_COUNTRY) return n;
  const code = currencyForCountry(country).code;
  const rate = rates?.[code];
  if (rate == null || !Number.isFinite(Number(rate))) return null;
  return n * Number(rate);
}
