/**
 * moneyFmt.js — currency-aware money formatters.
 *
 * Deliberately separate from format.js: `aggFmt`/`pctFmt` (the same
 * function object) and `aggCompact` are shared with non-money contexts
 * (percentages, Volume, OI) — adding currency conversion there would
 * corrupt those displays. These wrappers read the navbar currency
 * selector (`currencyStore.svelte.js`) reactively, convert via
 * `convertFromInr()`, and reuse `format.js`'s own decimal / K-L-C
 * grouping rules on the CONVERTED magnitude — never reimplementing
 * decimal rules from scratch.
 *
 * Unlike `aggFmt`/`aggCompact` (deliberately symbol-free — the column
 * header already conveys "this is money"), these formatters ALWAYS
 * prepend the selected currency's symbol. Once a selector exists, the
 * symbol is the only thing telling the operator which currency a given
 * number is actually in — including the INR default, so a value never
 * looks ambiguous between "still showing ₹" and "forgot to convert".
 *
 * Null-rate handling: when the operator has switched to a non-INR
 * currency and no rate is available (`currencyStore.convertFromInr`
 * returns `null`), the raw INR value is shown with a trailing `*`
 * marker — never a silently-wrong number in the wrong currency. (Spirit
 * of the existing `STALE@HH:MM` badge convention: explicit, short,
 * consistent — not a literal match, since there's no timestamp here.)
 *
 * MVP migration scope only (see docs/reference/frontend-ui.md "Navbar currency selector
 * with exchange-rate conversion"): `PositionStrip.svelte`'s `fmtMoney`,
 * `pulseColumns.js`'s money columns (via the `aggFmtGrid`-aliasing swap
 * in `MarketPulse.svelte`/`PerformancePage.svelte`), and
 * `PerformancePage.svelte`'s own money columns. Every other ₹ call site
 * in the app (`OptionsPayoff.svelte`, `NavBreakdown.svelte`, order-ticket
 * surfaces, the six duplicate `_fmtInr` helpers, chart tooltips,
 * `LogPanel.svelte`, `derivativesMath.js`'s OTM-distance strings, etc.)
 * is explicitly deferred to a future round and continues showing ₹/INR
 * regardless of the selector.
 */

import { aggFmt, aggCompact } from '$lib/format';
import { currencyStore } from '$lib/data/currencyStore.svelte.js';

/**
 * Format a ₹-valued aggregate (no K/L/C compacting) in the operator's
 * selected display currency. Mirrors `aggFmt`'s own null/non-finite
 * handling (`—`) and decimal rule, plus `inrCompact`'s sign-placement
 * convention (minus BEFORE the symbol).
 * @param {number|null|undefined} v
 * @param {{ signed?: boolean }} [opts]
 * @returns {string}
 */
export function moneyFmt(v, { signed = false } = {}) {
  if (v == null || !isFinite(v)) return '—';
  const n = Number(v);
  const converted = currencyStore.convertFromInr(n);
  if (converted == null) {
    const sign = n < 0 ? '-' : (signed && n > 0 ? '+' : '');
    return `${sign}₹${aggFmt(Math.abs(n))}*`;
  }
  const sign = converted < 0 ? '-' : (signed && converted > 0 ? '+' : '');
  return `${sign}${currencyStore.symbol}${aggFmt(Math.abs(converted))}`;
}

/**
 * Compact (K/L/C) ₹-valued aggregate in the operator's selected display
 * currency. Reuses `aggCompact`'s own K/L/C logic on the magnitude —
 * `aggCompact` is always called with a non-negative value so its
 * internal branches never embed a second sign (same technique
 * `format.js`'s own `inrCompact` uses, for the same reason).
 * @param {number|null|undefined} v
 * @param {{ signed?: boolean, spaced?: boolean, bare?: boolean }} [opts] `bare` omits the currency symbol (still converts).
 * @returns {string}
 */
export function moneyCompact(v, { signed = false, spaced = false, bare = false } = {}) {
  if (v == null || !isFinite(v)) return '—';
  const n = Number(v);
  const converted = currencyStore.convertFromInr(n);
  if (bare) {
    // Symbol-free (column/chip context already says "money"): same K/L/C
    // compacting as `aggCompact`, but on the CONVERTED magnitude. A missing
    // rate shows the raw INR figure with the `*` marker.
    return converted == null ? `${aggCompact(n)}*` : aggCompact(converted);
  }
  if (converted == null) {
    const sign = n < 0 ? '-' : (signed && n > 0 ? '+' : '');
    const abs = Math.abs(n);
    const sep = spaced && abs >= 1_000 ? ' ' : '';
    return `${sign}₹${sep}${aggCompact(abs)}*`;
  }
  const sign = converted < 0 ? '-' : (signed && converted > 0 ? '+' : '');
  const abs = Math.abs(converted);
  const sep = spaced && abs >= 1_000 ? ' ' : '';
  return `${sign}${currencyStore.symbol}${sep}${aggCompact(abs)}`;
}

/**
 * ag-Grid value formatter wrapping `moneyCompact` — null-safe, matching
 * `aggFmtGrid`'s own `null` -> `''` convention (NOT `moneyCompact`'s own
 * `'—'`), so aliasing an existing `aggFmtGrid` import to this formatter
 * changes nothing about how a grid renders an ABSENT value, only how a
 * PRESENT value is rendered (see MarketPulse.svelte / PerformancePage.
 * svelte's `import { moneyFmtGrid as aggFmtGrid } ...` swap).
 * @param {{ value: any }} p
 * @returns {string}
 */
export function moneyFmtGrid({ value }) { return value == null ? '' : moneyCompact(value); }
