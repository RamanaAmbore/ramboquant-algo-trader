/**
 * countryMath.js — pure country/exchange helpers over the generated
 * exchange registry (`$lib/generated/exchanges.json`). No runes, no DOM.
 *
 * Registry keys `countries` / `exchange_meta` are additive; every helper
 * tolerates them being absent and falls back to DEFAULT_COUNTRY /
 * DEFAULT_CURRENCY (the one documented default).
 */
import exchangeRegistry from '$lib/generated/exchanges.json';

export const DEFAULT_COUNTRY = 'IN';
export const DEFAULT_CURRENCY = 'INR';
export const COUNTRY_ALL = 'ALL';

const _ALL = /** @type {string[]} */ (exchangeRegistry.all_exchanges || []);
const _FO = new Set(exchangeRegistry.fo_exchanges || []);
const _META = /** @type {Record<string, {country?: string, currency?: string}>} */ (
  /** @type {any} */ (exchangeRegistry).exchange_meta || {}
);
const _COUNTRIES = /** @type {string[]} */ (/** @type {any} */ (exchangeRegistry).countries || []);

const _up = (/** @type {any} */ s) => String(s ?? '').trim().toUpperCase();

export function countryForExchange(/** @type {string} */ code) {
  return _META[_up(code)]?.country || DEFAULT_COUNTRY;
}

export function currencyForExchange(/** @type {string} */ code) {
  return _META[_up(code)]?.currency || DEFAULT_CURRENCY;
}

/** Exchanges of one country, registry order. 'ALL'/empty -> every exchange. */
export function exchangesForCountry(/** @type {string} */ cc) {
  const c = _up(cc);
  if (!c || c === COUNTRY_ALL) return [..._ALL];
  return _ALL.filter((e) => countryForExchange(e) === c);
}

/** Distinct countries, registry order; never empty. */
export function countriesAvailable() {
  const seen = [];
  for (const c of _COUNTRIES.length ? _COUNTRIES : _ALL.map(countryForExchange)) {
    if (c && !seen.includes(c)) seen.push(c);
  }
  return seen.length ? seen : [DEFAULT_COUNTRY];
}

/** Country of an account code; DEFAULT_COUNTRY when unknown / absent. */
export function accountCountry(/** @type {string} */ accountCode, /** @type {any[]} */ accountsList) {
  const code = String(accountCode ?? '');
  if (!code || !Array.isArray(accountsList)) return DEFAULT_COUNTRY;
  const a = accountsList.find((x) => String(x?.account_id ?? x?.account ?? x) === code);
  return _up(a?.country) || DEFAULT_COUNTRY;
}

/** Does a row belong to the selected country? 'ALL' matches everything. */
export function rowInCountry(/** @type {any} */ row, /** @type {string} */ selected, /** @type {any[]} */ accountsList) {
  const sel = _up(selected);
  if (!sel || sel === COUNTRY_ALL) return true;
  const acct = String(row?.account ?? row?.account_id ?? '');
  if (acct && Array.isArray(accountsList)) {
    const a = accountsList.find((x) => String(x?.account_id ?? x?.account ?? x) === acct);
    if (a && a.country) return _up(a.country) === sel;
  }
  const ex = row?.exchange ?? row?.e;
  if (ex) return countryForExchange(ex) === sel;
  return DEFAULT_COUNTRY === sel;
}

/** Account codes (strings) of `codes` that belong to `selected`. */
export function filterAccountsByCountry(/** @type {string[]} */ codes, /** @type {string} */ selected, /** @type {any[]} */ accountsList) {
  const sel = _up(selected);
  if (!sel || sel === COUNTRY_ALL) return codes;
  return codes.filter((c) => accountCountry(c, accountsList) === sel);
}

/** Is this account inside the selected country? 'ALL'/empty selects every account. */
export function accountInCountry(/** @type {any} */ account, /** @type {string} */ selected, /** @type {any[]} */ accountsList) {
  const sel = _up(selected);
  if (!sel || sel === COUNTRY_ALL) return true;
  return accountCountry(String(account ?? ''), accountsList) === sel;
}

/** True only when the selected country actually hides at least one of `accounts`. */
export function isCountryNarrowed(/** @type {any[]} */ accounts, /** @type {string} */ selected, /** @type {any[]} */ accountsList) {
  const sel = _up(selected);
  if (!sel || sel === COUNTRY_ALL) return false;
  return (accounts ?? []).some((a) => !accountInCountry(a, sel, accountsList));
}

/** Cash-market (non-F&O) exchange, from the registry. */
export function isCashExchange(/** @type {string} */ code) {
  const c = _up(code);
  return _ALL.includes(c) && !_FO.has(c);
}

// Order-ticket offered-exchange preference by instrument kind. These are
// ORDER-OF-PREFERENCE lists (not registry facts), filtered to the registry
// so a removed exchange disappears. Pinned to the pre-registry outputs.
const _FUT_PREF = ['NFO', 'BFO', 'MCX', 'CDS'];
const _OPT_PREF = ['NFO', 'BFO'];
const _inReg = (/** @type {string[]} */ l) => l.filter((e) => _ALL.includes(e));

/** Static per-kind exchange fallback for the order ticket. */
export function kindExchangeFallback(/** @type {boolean} */ isEquity, /** @type {string} */ kind) {
  const cash = _ALL.filter((e) => !_FO.has(e));
  if (isEquity) return cash;
  if (kind === 'CE' || kind === 'PE') return _inReg(_OPT_PREF);
  if (kind === 'FUT') return _inReg(_FUT_PREF);
  return [...cash, ..._inReg(_FUT_PREF)].filter((e, i, a) => a.indexOf(e) === i);
}
