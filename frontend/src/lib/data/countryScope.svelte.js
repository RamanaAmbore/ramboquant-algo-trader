// countryScope.svelte.js — shared selected-country scope (runes singleton).
//
// Thin wrapper: all logic lives in countryMath.js (Vitest cannot import
// .svelte.js). SEPARATE from currencyStore.svelte.js (display currency
// `region`) — do not merge. Default "IN"; persisted under
// 'ramboq.countryScope.v1'. Hosts read `countryScope.selected` (reactive
// getter) and write via `countryScope.set(cc)`.

import { DEFAULT_COUNTRY, COUNTRY_ALL, countriesAvailable } from '$lib/data/countryMath.js';

const _LS_KEY = 'ramboq.countryScope.v1';

function _valid(/** @type {any} */ v) {
  const s = String(v ?? '').toUpperCase();
  return s === COUNTRY_ALL || countriesAvailable().includes(s) ? s : '';
}

function _read() {
  try {
    if (typeof localStorage === 'undefined') return DEFAULT_COUNTRY;
    return _valid(localStorage.getItem(_LS_KEY)) || DEFAULT_COUNTRY;
  } catch { return DEFAULT_COUNTRY; }
}

function _create() {
  let _selected = $state(_read());
  return {
    get selected() { return _selected; },
    set(/** @type {string} */ cc) {
      const v = _valid(cc);
      if (!v) return;
      _selected = v;
      try { localStorage.setItem(_LS_KEY, v); } catch { /* ignore */ }
    },
  };
}

export const countryScope = _create();
