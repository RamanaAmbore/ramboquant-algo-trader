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
 * imports and wraps it, and re-exports `CURRENCY_REGIONS` so a consumer
 * importing from currencyStore.svelte.js (the documented public entry
 * point) sees the exact same map.
 *
 * 2026-12-14 rename (was `country`/`Country`/`COUNTRY_CURRENCY`/
 * `DEFAULT_COUNTRY`): this module used to deliberately reuse the
 * country-code vocabulary established for the country-code backlog plan
 * (`VisitorLog.country` / a future `BrokerAccount.country`), on the
 * reasoning that a display-currency selector and a jurisdiction field are
 * close enough in shape to share one vocabulary. That plan is still just
 * a backlog item (no model has a `country` field yet — see
 * `project_country_code_exchange_backlog`), but once it lands, a real
 * `BrokerAccount.country` would mean something genuinely different from
 * this selector's "which currency symbol to show" — the account's own
 * broker jurisdiction/exchange-country, never a display preference an
 * operator can freely switch. Sharing the bare word "country" between
 * those two unrelated concepts in the same codebase would be confusing
 * the moment that field exists. Renamed ahead of that landing, while the
 * surface touched is still small: `region`/`Region`/`CURRENCY_REGIONS`/
 * `DEFAULT_CURRENCY_REGION` throughout this feature's own files and their
 * direct consumers. The underlying ISO-2 values and the persisted
 * localStorage key text are UNCHANGED (`'IN'`, `'rbq.cache.currency-
 * country.v1'` — the key string is stored user data, not vocabulary;
 * renaming it would silently reset every operator's saved preference to
 * INR for no behavioural benefit). This is a naming-only change with no
 * behavioural effect — see CLAUDE.md's "Navbar currency selector" entry
 * for the feature's actual behaviour (which `COUNTRY_CURRENCY` is named
 * there; unaffected by this rename since it's documentation, not code).
 */

/** Default / fallback ISO-2 currency-region when none is persisted or the
 *  persisted value is unrecognised. */
export const DEFAULT_CURRENCY_REGION = 'IN';

/**
 * ISO-2 currency-region -> displayed currency. `EU` is not a real
 * ISO-3166 country but is the established pseudo-code for "Euro" (same
 * convention as the `.eu` TLD / EU VAT numbers) — this map keys by
 * "which currency to show", never legal residency or a broker account's
 * own jurisdiction, so it's the right fit here. A further currency is a
 * frontend-only addition (add a row here + the navbar dropdown picks it
 * up automatically via `Object.keys(CURRENCY_REGIONS)`).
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
export const CURRENCY_REGIONS = {
  IN: { code: 'INR', symbol: '₹' },
  US: { code: 'USD', symbol: '$' },
  GB: { code: 'GBP', symbol: '£' },
  EU: { code: 'EUR', symbol: '€' },
  AE: { code: 'AED', symbol: 'AED' },
};

/**
 * @param {unknown} v
 * @returns {boolean} true when `v` is a recognised ISO-2 key of CURRENCY_REGIONS
 */
export function isValidCurrencyRegion(v) {
  return typeof v === 'string' && Object.prototype.hasOwnProperty.call(CURRENCY_REGIONS, v);
}

/**
 * @param {string} region - ISO-2 currency-region code
 * @returns {{code: string, symbol: string}} the currency for `region`,
 *   falling back to DEFAULT_CURRENCY_REGION's currency for an unrecognised code
 */
export function currencyForRegion(region) {
  return CURRENCY_REGIONS[region] ?? CURRENCY_REGIONS[DEFAULT_CURRENCY_REGION];
}

/**
 * Pure conversion core (no runes, no store reads) — the single place the
 * INR -> selected-currency math lives.
 *
 * - Returns the SAME number unconverted when `region` is the default
 *   ('IN') — INR values are never "converted" to themselves.
 * - Returns `null` — never a silent INR fallback — when `region` is a
 *   genuinely-switched, non-default currency region with no resolvable
 *   rate in `rates`. The caller (a formatter) decides how to render that:
 *   show the raw INR value with an explicit "rate unavailable" marker,
 *   never guess at a number.
 * - Returns `null` for a null/undefined/non-finite `valueInInr` — there
 *   is nothing to convert.
 *
 * Direction: `GET /api/meta/fx-rates` returns rates shaped as
 * "1 INR = X <code>" (`{base: "INR", rates: {"USD": <rate>, ...}}`), so
 * converting FROM INR TO the selected currency multiplies by the cached
 * rate for that currency's code.
 *
 * @param {number|null|undefined} valueInInr
 * @param {string} region - ISO-2 currency-region code (selected display region)
 * @param {Record<string, number>|null|undefined} rates - `{code: rate}` table from the fx-rates endpoint
 * @returns {number|null}
 */
export function convertFromInrPure(valueInInr, region, rates) {
  if (valueInInr == null || !Number.isFinite(Number(valueInInr))) return null;
  const n = Number(valueInInr);
  if (region === DEFAULT_CURRENCY_REGION) return n;
  const code = currencyForRegion(region).code;
  const rate = rates?.[code];
  if (rate == null || !Number.isFinite(Number(rate))) return null;
  return n * Number(rate);
}
