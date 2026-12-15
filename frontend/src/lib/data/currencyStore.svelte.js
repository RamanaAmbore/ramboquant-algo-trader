/**
 * currencyStore.svelte.js — navbar currency selector state (Svelte 5
 * runes singleton; same module shape as chartStore.svelte.js /
 * activityStore.svelte.js: a single module-level object with
 * `$state`-backed reactive getters, no class).
 *
 * Scoped MVP — see docs/reference/frontend-ui.md "Navbar currency selector with
 * exchange-rate conversion" for the full design + the deferred-files
 * list. `CURRENCY_REGIONS` (re-exported from currencyMath.js, see that
 * module for why the pure math lives there) derives the displayed
 * currency from the selected region.
 *
 * 2026-12-14 rename (was `country`/`Country`/`setCountry`): see
 * currencyMath.js's own doc comment for the full rationale — this was a
 * display-currency-only concept wearing the country-code backlog plan's
 * vocabulary, renamed ahead of a future, genuinely different
 * `BrokerAccount.country` field landing. Naming-only; `region`'s values
 * are the identical ISO-2 codes `country` held. The persisted
 * localStorage key text is UNCHANGED on purpose (stored user data, not
 * vocabulary — see `_REGION_LS_KEY` below).
 *
 * Persistence: `region` is persisted to localStorage via the SAME
 * `readChartPref`/`writeChartPref` idiom `chartStore.svelte.js` already
 * uses for its own persisted fields. This is the `.svelte.js`
 * (runes-mode) sibling of `stores.js`'s `writable()` + `.subscribe()`
 * convention `includeHoldings`/`executionMode` use — those two live in a
 * plain (non-runes) file; this file is `.svelte.js`, so it follows the
 * project's existing runes-mode persistence idiom instead of inventing a
 * third pattern.
 *
 * Rate fetch: `GET /api/meta/fx-rates` once on `init()` (call from
 * `(algo)/+layout.svelte`'s `onMount`), refreshed every 24h via
 * `visibleInterval` — the SAME pause-while-hidden mechanism
 * `createMarketOpenPoll`/the broker-health poller/`marketDataStores.
 * svelte.js`'s own book pollers already use (see `stores.js`), not a
 * bare `setInterval`. A fetch failure is silent (matches
 * `fetchMarketStatus`'s own "resolves silently on failure" convention)
 * and simply leaves the previously-cached rate table (or `null`) in
 * place for `convertFromInr()` to keep using.
 *
 * `version` is a plain incrementing counter bumped on every region
 * switch. ag-Grid caches rendered cell output outside Svelte's
 * reactivity graph, so a money column's `valueFormatter` never re-runs
 * on its own when the selected currency changes — grid-owning
 * components (MarketPulse.svelte, PerformancePage.svelte) watch
 * `currencyStore.version` in a plain `$effect` and call
 * `gridApi.refreshCells({force: true})` when it changes (see those
 * files' own "currency switch" effect, mirroring the existing
 * `$instrumentsCacheVersion` -> `refreshCells` pattern already in
 * PerformancePage.svelte). A non-grid consumer (PositionStrip.svelte's
 * plain-DOM pills) needs no such signal — reading `currencyStore.symbol`
 * / `.rates` directly inside a template expression is already tracked
 * by Svelte's own reactivity.
 */

import { readChartPref, writeChartPref } from '$lib/data/chartPrefs';
import { visibleInterval } from '$lib/stores';
import { fetchFxRates } from '$lib/api';
import {
  CURRENCY_REGIONS,
  DEFAULT_CURRENCY_REGION,
  isValidCurrencyRegion,
  currencyForRegion,
  convertFromInrPure,
} from '$lib/data/currencyMath.js';

export { CURRENCY_REGIONS };

// Key text UNCHANGED on purpose (2026-12-14 rename) — this is stored user
// data (a persisted operator preference), not vocabulary. Renaming it
// would silently reset every operator's saved currency choice to INR on
// their next load, for zero behavioural benefit.
const _REGION_LS_KEY = 'rbq.cache.currency-country.v1';
const _RATE_REFRESH_MS = 24 * 60 * 60 * 1000; // 24h

function createCurrencyStore() {
  let _region = $state(readChartPref(_REGION_LS_KEY, DEFAULT_CURRENCY_REGION, isValidCurrencyRegion));

  /** @type {Record<string, number> | null} */
  let _rates   = $state(/** @type {Record<string, number> | null} */ (null));
  /** @type {string | null} */
  let _asOf    = $state(/** @type {string | null} */ (null));
  let _loaded  = $state(false);
  let _loading = $state(false);
  // Bumped on every region switch — see module doc comment above.
  let _version = $state(0);

  /** @type {(() => void) | null} */
  let _pollTeardown = null;
  // Set SYNCHRONOUSLY at the top of init(), before the first `await` —
  // 2026-12-11 fix. The old guard (`if (_pollTeardown) return`) only
  // protects AFTER `_fetchRates()` resolves, so two `init()` calls fired
  // back-to-back (e.g. a remount racing the first call's in-flight fetch)
  // both pass the guard, both await concurrently, and both then call
  // `visibleInterval(...)` — the second assignment overwrites
  // `_pollTeardown`, silently leaking the first interval with no way to
  // ever tear it down. `_initStarted` closes that window: it's true the
  // instant `init()` is entered, so a concurrent second call bails
  // immediately, before its own `_fetchRates()` ever starts.
  let _initStarted = false;

  const _currency = $derived(currencyForRegion(_region));

  async function _fetchRates() {
    _loading = true;
    try {
      const res = await fetchFxRates();
      // Genuine fetch-failure-with-no-fresh-cache on the backend side:
      // rates comes back null. Keep whatever table we already have
      // rather than clobbering a good cached table with null.
      if (res && res.rates != null) {
        _rates = res.rates;
        _asOf  = res.as_of ?? null;
      }
    } catch {
      // Silent — matches fetchMarketStatus's convention: a backend
      // outage just leaves the previously-cached rate table (or null)
      // in place for convertFromInr() to keep using.
    } finally {
      _loading = false;
    }
  }

  return {
    // ── Getters (reactive) ──────────────────────────────────────────
    // `region` (renamed 2026-12-14, was `country`) — see this module's
    // own doc comment above for why.
    get region()   { return _region; },
    get currency() { return _currency.code; },
    get symbol()   { return _currency.symbol; },
    get rates()    { return _rates; },
    get asOf()     { return _asOf; },
    get loaded()   { return _loaded; },
    get loading()  { return _loading; },
    get version()  { return _version; },

    /**
     * Switch the active currency-region (and its derived currency).
     * Persists to localStorage and bumps `version` so grid-owning
     * components can force an ag-Grid `refreshCells`. Ignores an
     * unknown region code (defends against a corrupt localStorage value
     * or a future-dropdown typo) and a no-op re-pick of the already-
     * active region. Renamed 2026-12-14, was `setCountry`.
     * @param {string} v
     */
    setRegion(v) {
      if (!isValidCurrencyRegion(v) || v === _region) return;
      _region = v;
      writeChartPref(_REGION_LS_KEY, _region);
      _version += 1;
    },

    /**
     * Convert a ₹ (INR) value to the operator's selected display
     * currency. See `convertFromInrPure`'s doc comment (currencyMath.js)
     * for the full contract — unconverted pass-through for the default
     * region, `null` (never a silent INR fallback) when switched to a
     * non-default currency region with no resolvable rate.
     * @param {number|null|undefined} valueInInr
     * @returns {number|null}
     */
    convertFromInr(valueInInr) {
      return convertFromInrPure(valueInInr, _region, _rates);
    },

    /**
     * One-shot fetch + 24h visibility-aware refresh. Call once from
     * `(algo)/+layout.svelte`'s `onMount`. Idempotent — a second call
     * is a no-op once the poll is already running.
     * @returns {Promise<void>}
     */
    async init() {
      if (_initStarted) return;
      _initStarted = true;
      await _fetchRates();
      _loaded = true;
      _pollTeardown = visibleInterval(() => { _fetchRates(); }, _RATE_REFRESH_MS);
    },
  };
}

export const currencyStore = createCurrencyStore();
