import { writable } from 'svelte/store';
import { _setExpiryLookup, symbolRoot } from './decomposeSymbol.js';
import { seedRootMapFromInstruments, getVirtualRoots } from './rootOf.js';
import { isMcxFutureStillCurrent, todayIST } from '../dateFormat.js';

// Default-exchange priority (lower wins) — mirrors backend EXCHANGE_PRIORITY,
// which is the registry's own all_exchanges order. Unknown exchanges rank last.
import { exchangeRank as _exchRank } from '$lib/data/exchangeSegment.js';
import { lotSizeFrom } from '$lib/data/lotSize.js';
const _DERIV_TYPES = new Set(['CE', 'PE', 'FUT']);

/**
 * Reactive signal bumped once each time `_buildIndexes` finishes — i.e.
 * the instruments cache has just been (re)populated and `getInstrument`
 * is now ready to serve expiry / lot-size / exchange lookups.
 *
 * Why: Svelte 5 `$derived` only re-fires when its reactive dependencies
 * change. The legacy plain-let `_byTradingsymbol` is invisible to Svelte,
 * so `<LegLabel>` rendering before the cache loaded would compute
 * `getInstrument(sym) → null → bare "26JUN"` and NEVER re-render once
 * the cache populated (the operator saw CRUDEOIL options stuck at
 * "26JUN" with no day after my expiry-day fix landed). Components that
 * read instrument metadata inside a derivation now subscribe to this
 * store; the bump triggers their re-evaluation.
 */
export const instrumentsCacheVersion = writable(0);

// Instrument universe — loaded once per trading day, cached in IndexedDB.
// Exposes prefix search, symbol lookup, and option-chain helpers for the
// command-line autocomplete.
//
// Data source: GET /api/instruments (Kite master dump, ~90k rows).
// Field abbreviations match the API payload:
//   s  tradingsymbol
//   e  exchange
//   t  instrument_type (EQ / FUT / CE / PE)
//   u  underlying name
//   x  expiry (YYYY-MM-DD)
//   k  strike
//   ls lot_size
//   ts tick_size

const DB_NAME  = 'ramboq';
const STORE    = 'instruments';
const META_KEY = 'meta';
const ITEMS_KEY = 'items';
// Bump this when the index-building logic changes (e.g. _derivedUnderlying)
// OR when the backend instruments payload semantics change (e.g. MCX lot
// size overrides at v4 — Kite's instruments dump reports lot_size=1 for
// every MCX commodity, so the backend now applies hardcoded multipliers).
// v5: added _exchangesBySymbol multi-listing index — force a clean refetch
// so every browser rebuilds the index from a known-good items list rather
// than trusting partial state from a prior session's cache.
// v6: MCX lot-size override correctness fix (audit 2026-07-01) — browsers
// that haven't cleared IndexedDB since before v5 may hold stale lot_size=1
// rows for MCX options (CRUDEOIL CE/PE). Bumping forces a fresh fetch from
// /api/instruments so every browser gets the corrected lot_size values.
const INDEX_SCHEMA_VERSION = 6;

// Module-level runtime caches (rebuilt on each page load)
let _items            = null;  // full list
let _byTradingsymbol  = null;  // Map<string, Instrument>
let _exchangesBySymbol = null; // Map<string, string[]> — multi-listing index for dual-listed equities (RELIANCE on NSE+BSE, etc.)
let _underlyings      = null;  // Set<string>
let _underlyingsSorted = null; // sorted array for prefix scan
let _tradingsymbolsSorted = null; // sorted array of all tradingsymbols for prefix scan
// _tradingsymbolsByArrival[i] / _symOrder — 2026-12 perf fix (searchByPrefix):
// _tradingsymbolsByArrival is `Array.from(byTradingsymbol.keys())` — one
// entry per unique (first-write-wins deduped) tradingsymbol, in Map
// INSERTION/ARRIVAL order (= original `items` array order). _symOrder is a
// same-length Int32Array permutation of indices into that array, sorted so
// `_tradingsymbolsByArrival[_symOrder[j]]` is alphabetically ascending —
// i.e. `_tradingsymbolsSorted[j] === _tradingsymbolsByArrival[_symOrder[j]]`.
// Lets `searchByPrefix` binary-search for the (small) set of symbols
// matching a prefix, then reconstruct ORIGINAL arrival order for just that
// subset — instead of linearly scanning the full ~133k+-row Map on every
// keystroke while still returning the exact same subset in the exact same
// order the old linear scan did.
let _tradingsymbolsByArrival = null;
let _symOrder = null;
let _byUnderlyingType = null;  // Map<`${u}|${t}`, Instrument[]>
let _loadPromise      = null;

function _openDB() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(STORE)) {
        db.createObjectStore(STORE);
      }
    };
    req.onerror   = () => reject(req.error);
    req.onblocked = () => reject(new Error('IndexedDB blocked'));
    req.onsuccess = () => resolve(req.result);
  });
}

async function _idbGet(key) {
  const db = await _openDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, 'readonly');
    const req = tx.objectStore(STORE).get(key);
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function _idbPut(key, value) {
  const db = await _openDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, 'readwrite');
    tx.objectStore(STORE).put(value, key);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

function _derivedUnderlying(it) {
  // For options/futures, the Kite `name` field carries the full company name
  // ("INTERGLOBE AVIATION"), NOT the ticker. The ticker prefix is embedded in
  // the tradingsymbol. The underlying is the longest pure-letter prefix before
  // any digit. Works for all Kite tradingsymbol formats:
  //   RELIANCE26APR1360CE       → RELIANCE   (monthly option)
  //   NIFTY2640722700CE         → NIFTY      (weekly option — no month letters)
  //   NIFTY25APRFUT             → NIFTY      (monthly future)
  //   CRUDEOIL25APRFUT          → CRUDEOIL   (commodity future)
  //   BANKNIFTY26APR51500CE     → BANKNIFTY
  //   RELIANCE                   → RELIANCE   (equity)
  return symbolRoot(it.s) || it.s;
}

// Exported solely for direct Vitest coverage of the exchange-collision
// dedup rule below (first-write-wins) — it mutates the same module-level
// state `getInstrument()`/`loadInstruments()` use, so a test calling this
// then reading `getInstrument()` exercises the real, shipped code path,
// never a hand-copied mirror of it.
export function _buildIndexes(items) {
  const byTradingsymbol  = new Map();
  const exchangesBySymbol = new Map();
  const underlyings      = new Set();
  const byUnderlyingType = new Map();
  const famRank          = new Map(); // `${u}|${t}` -> best exchange rank

  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    // Best-exchange-wins, NOT last-write-wins (2026-12-11 fix, originally first-write-wins; real-money
    // incident). `_EXCHANGES` in backend/api/routes/instruments.py was
    // widened 2026-12-09 to include every registry exchange, which added
    // NCO after MCX in iteration order (backend/shared/exchanges.py's
    // `_REGISTRY` order). A handful of MCX commodity tradingsymbols
    // (confirmed: GOLD/GOLDM-family) collide verbatim with a DIFFERENT
    // real NCO contract of the same name but a different expiry — and
    // NCO's lot_size comes back raw from Kite as 1 for these (the same
    // defect `_mcx_lot_size()`'s override table exists to patch, but that
    // override is MCX-scoped only, never applied to NCO). An unconditional
    // `.set()` here let the later NCO row silently overwrite the correct
    // MCX row for every shared-name symbol, so `getInstrument()` served
    // `ls=1` instead of the real lot size (10/100) for ordinary MCX
    // options. OrderTicket.svelte's `isFO = lotSize > 1` then read false,
    // so the ticket silently fell back to raw-qty submission while still
    // showing "Lots" mode (QtyInput's own gate is `lotSize > 0`) — the
    // backend's OWN lot_size resolution is unaffected and correctly
    // multiplies the (wrongly raw) submitted number by the real lot size,
    // producing drastically oversized live orders (confirmed: a rejected
    // qty=10000 MARGIN_SHORTFALL order for a symbol whose real lot_size is
    // 100). MCX is listed before NCO in the registry, so keeping the FIRST
    // entry per tradingsymbol restores MCX's priority — the one real,
    // actively-traded venue for these names — without removing NCO's own,
    // non-colliding contracts from the cache.
    // Feed-order independent (2026-12-15): replace when the incoming row's
    // exchange outranks the stored one, so NCO-before-MCX feeds still end on MCX.
    const _cur = byTradingsymbol.get(it.s);
    if (!_cur || _exchRank(it.e) < _exchRank(_cur.e)) byTradingsymbol.set(it.s, it);
    if (it.e) {
      const list = exchangesBySymbol.get(it.s);
      if (list) {
        if (!list.includes(it.e)) list.push(it.e);
      } else {
        exchangesBySymbol.set(it.s, [it.e]);
      }
    }
    const underlying = _derivedUnderlying(it);
    if (underlying) {
      underlyings.add(underlying);
      const key = `${underlying}|${it.t}`;
      if (_DERIV_TYPES.has(it.t) && it.e) {
        // One exchange per underlying|type family (2026-12-15 fix): MCX and
        // NCO share GOLD/GOLDM roots; mixing them surfaced NCO-only expiries
        // and strikes (no chain data, raw lot size 1) to chain/order
        // pickers. The best-priority exchange wins regardless of feed order.
        const rank = _exchRank(it.e);
        const cur = famRank.get(key);
        if (cur === undefined || rank < cur) {
          famRank.set(key, rank);
          byUnderlyingType.set(key, [it]);
          continue;
        }
        if (rank > cur) continue;
      }
      if (!byUnderlyingType.has(key)) byUnderlyingType.set(key, []);
      byUnderlyingType.get(key).push(it);
    }
  }

  // Publish atomically — all indexes ready before any consumer sees them.
  _items             = items;
  _byTradingsymbol   = byTradingsymbol;
  _exchangesBySymbol = exchangesBySymbol;
  _underlyings       = underlyings;
  _byUnderlyingType  = byUnderlyingType;
  _underlyingsSorted = Array.from(underlyings).sort();
  const tsByArrival = Array.from(byTradingsymbol.keys());
  const symOrder = new Int32Array(tsByArrival.length);
  for (let i = 0; i < tsByArrival.length; i++) symOrder[i] = i;
  // Plain `<`/`>` comparator — matches `_prefixMatch`'s own string compares
  // and the default `Array.prototype.sort()` this line previously used
  // (both are UTF-16 code-unit lexicographic order for ASCII tradingsymbol
  // strings), so `_tradingsymbolsSorted` built from this permutation below
  // is byte-identical to the old `Array.from(...).sort()` result.
  symOrder.sort((a, b) => {
    const ka = tsByArrival[a], kb = tsByArrival[b];
    return ka < kb ? -1 : ka > kb ? 1 : 0;
  });
  _tradingsymbolsByArrival = tsByArrival;
  _symOrder = symOrder;
  _tradingsymbolsSorted = Array.from(symOrder, (idx) => tsByArrival[idx]);
  _setExpiryLookup((sym) => {
    const inst = _byTradingsymbol?.get(String(sym || '').toUpperCase());
    return inst?.x || null;
  });
  seedRootMapFromInstruments(items);
  instrumentsCacheVersion.update((n) => n + 1);
}

// Match the API's cycle_date (date in Asia/Kolkata) — one SSOT in dateFormat.js.
const _todayIST = todayIST;

async function _fetchAndCache() {
  const { fetchInstruments } = await import('$lib/api');
  const data = await fetchInstruments();
  // Store compact form + schema version so stale caches are invalidated
  await _idbPut(META_KEY, {
    cycle_date: data.cycle_date,
    count: data.count,
    cached_at: Date.now(),
    schema_version: INDEX_SCHEMA_VERSION,
  });
  await _idbPut(ITEMS_KEY, data.items);
  return data.items;
}

export async function loadInstruments({ forceRefresh = false } = {}) {
  if (_items && !forceRefresh) return _items;
  if (_loadPromise && !forceRefresh) return _loadPromise;

  _loadPromise = (async () => {
    let items = null;
    if (!forceRefresh) {
      try {
        const meta = await _idbGet(META_KEY);
        const today = _todayIST();
        if (meta && meta.cycle_date === today
            && meta.schema_version === INDEX_SCHEMA_VERSION) {
          items = await _idbGet(ITEMS_KEY);
        }
      } catch (e) { /* ignore — fall through to fetch */ }
    }
    if (!items) items = await _fetchAndCache();
    _buildIndexes(items);
    return items;
  })();

  try { return await _loadPromise; }
  finally { _loadPromise = null; }
}

// ---------------------------------------------------------------------------
// Search helpers
// ---------------------------------------------------------------------------

/** Binary search `sortedArr` for the index of its first element >= `needle`
 *  (both already uppercase). Shared by `_prefixMatch` and
 *  `_matchingArrivalIndices` so the two never drift on comparison rules. */
function _lowerBound(sortedArr, needle) {
  let lo = 0, hi = sortedArr.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (sortedArr[mid] < needle) lo = mid + 1; else hi = mid;
  }
  return lo;
}

function _prefixMatch(sortedArr, prefix, limit = 20) {
  if (!prefix) return sortedArr.slice(0, limit);
  const p = prefix.toUpperCase();
  const out = [];
  let lo = _lowerBound(sortedArr, p);
  while (lo < sortedArr.length && sortedArr[lo].startsWith(p) && out.length < limit) {
    out.push(sortedArr[lo]);
    lo++;
  }
  return out;
}

/**
 * All ARRIVAL indices (into `_tradingsymbolsByArrival`) of tradingsymbols
 * matching uppercase prefix `p`, restored to ORIGINAL Map insertion order —
 * i.e. exactly the set+order a linear scan of `_byTradingsymbol` filtering
 * on `sym.startsWith(p)` would visit, computed via a binary-search range
 * over `_tradingsymbolsSorted`/`_symOrder` instead of a full ~133k+-row scan.
 * No `limit` here — `searchByPrefix` applies its own `cap` while walking
 * the result in arrival order, matching the old early-break semantics
 * exactly (a `limit` applied HERE, pre-sort, would cap the alphabetically-
 * first matches rather than the arrival-order-first ones).
 *
 * @param {string} p  already-uppercase prefix
 * @returns {number[]}
 */
function _matchingArrivalIndices(p) {
  if (!_tradingsymbolsSorted || !_symOrder) return [];
  let lo = _lowerBound(_tradingsymbolsSorted, p);
  const arrivalIdx = [];
  while (lo < _tradingsymbolsSorted.length && _tradingsymbolsSorted[lo].startsWith(p)) {
    arrivalIdx.push(_symOrder[lo]);
    lo++;
  }
  arrivalIdx.sort((a, b) => a - b); // restore original Map/arrival order
  return arrivalIdx;
}

/** Suggest underlying names matching the given prefix (case-insensitive). */
export function suggestUnderlyings(prefix, limit = 20) {
  if (!_underlyingsSorted) return [];
  return _prefixMatch(_underlyingsSorted, prefix, limit);
}

/** Suggest full tradingsymbols (e.g. "NIFTY26APR22500CE", "RELIANCE")
 *  matching the given prefix (case-insensitive) — the CLI's `symbol=`
 *  value dropdown (2026-10-15, operator request). Unlike
 *  `suggestUnderlyings` (a few hundred underlyings), the full
 *  tradingsymbol universe is ~90k rows, so callers MUST pass a
 *  non-empty prefix of meaningful length — an empty/short prefix
 *  still works here (returns the first `limit` alphabetically) but
 *  callers decide the "how many chars before suggesting" threshold.
 *
 *  Virtual roots (GOLD / GOLD_NEXT / CRUDEOIL / CRUDEOIL_NEXT, etc.)
 *  are injected ahead of real tradingsymbol matches (2026-10-17,
 *  operator: "does agent cli recognize virtual roots? ... does it show
 *  in dropdown. this should be consistent across") — `searchByPrefix`
 *  (the picker every OTHER symbol-entry surface in the app uses —
 *  Order Ticket, Chain, watchlist add) already injects these; this was
 *  the one dropdown that didn't, so a bare root like "CRUDEOIL" never
 *  showed up while typing a CLI `symbol=` value. Synchronous (unlike
 *  `searchByPrefix`, which awaits `loadInstruments()` + a dynamic
 *  import) because this function must stay sync for the CLI's
 *  keystroke-driven suggestion list — `getVirtualRoots` itself is a
 *  pure, already-synchronous function, so no async boundary is needed. */
export function suggestTradingsymbols(prefix, limit = 50) {
  if (!_tradingsymbolsSorted) return [];
  const p = String(prefix || '').toUpperCase();
  const virt = [];
  for (const exch of ['MCX', 'CDS']) {
    for (const v of getVirtualRoots(exch)) {
      if (!p || v.s.startsWith(p)) virt.push(v.s);
    }
  }
  virt.sort();
  const real = _prefixMatch(_tradingsymbolsSorted, prefix, limit);
  return [...virt, ...real].slice(0, limit);
}

/**
 * List underlyings that have contracts of the given type (CE/PE/FUT/EQ),
 * filtered by prefix. Returns up to `limit` sorted matches.
 */
export function listUnderlyingsByType(type, prefix = '', limit = 20) {
  if (!_byUnderlyingType || !_underlyingsSorted) return [];
  const t = String(type).toUpperCase();
  const p = String(prefix || '').toUpperCase();
  // Predicate differs by type: EQ checks the top-level EQ instrument row;
  // CE/PE/FUT check the `underlying|type` derivative-family index.
  const has = (t === 'EQ')
    ? (u) => {
        const eq = _byTradingsymbol && _byTradingsymbol.get(u);
        return !!(eq && eq.t === 'EQ');
      }
    : (u) => _byUnderlyingType.has(`${u}|${t}`);
  const out = [];
  for (const u of _underlyingsSorted) {
    if (p && !u.startsWith(p)) continue;
    if (has(u)) out.push(u);
    if (out.length >= limit) break;
  }
  return out;
}

/** Look up a single tradingsymbol (exact match, case-insensitive). */
export function getInstrument(tradingsymbol) {
  if (!_byTradingsymbol || !tradingsymbol) return null;  // blank = not found (#54)
  return _byTradingsymbol.get(String(tradingsymbol).toUpperCase()) || null;
}

/**
 * Lot size for a tradingsymbol (issue 187): cache `ls`, else `row.lot_size`, else 0
 * (unknown; never 1). See lotSize.js.
 * @param {string} symbol
 * @param {{lot_size?: number|null}|null} [row]
 */
export function lotSizeFor(symbol, row) {
  return lotSizeFrom(getInstrument(symbol), row);
}

/** Every exchange a tradingsymbol trades on. Most symbols return
 *  one entry; dual-listed equities (RELIANCE / IFCI / etc.) return
 *  ['NSE', 'BSE']. Empty array on cache miss (instruments cache
 *  not loaded yet) so the OrderTicket can fall back to the static
 *  kind-appropriate list. */
export function listExchangesForSymbol(tradingsymbol) {
  if (!_exchangesBySymbol) return [];
  return _exchangesBySymbol.get(String(tradingsymbol || '').toUpperCase()) || [];
}

/**
 * Search instruments by tradingsymbol prefix (case-insensitive).
 * Results are returned in four buckets (priority order):
 *   1. Virtual roots (GOLD, GOLD_NEXT for MCX/CDS) — auto-roll convention
 *   2. Equity / index symbols (shorter, tradable spot)
 *   3. Real futures contracts (FUT)
 *   4. Option contracts (CE / PE)
 *
 * Returns up to `limit` matches. Used by the watchlist add-symbol typeahead
 * and SymbolSearchInput.
 */
/**
 * Collect virtual-root symbols (MCX/CDS auto-roll conventions) whose
 * symbol matches the given uppercase prefix.
 *
 * @param {string} p  UPPER-CASE prefix
 * @returns {Promise<any[]>}
 */
async function _collectVirtualRoots(p) {
  const { getVirtualRoots } = await import('./rootOf.js');
  const virt = [];
  for (const exch of ['MCX', 'CDS']) {
    for (const v of getVirtualRoots(exch)) {
      if (v.s.startsWith(p)) virt.push(v);
    }
  }
  return virt;
}

/**
 * Classify a Kite instrument into one of three search buckets.
 *   'eq'  — equity, index, ETF (t === 'EQ' or blank)
 *   'fut' — futures contract (t === 'FUT')
 *   'ct'  — options contract (CE / PE / anything else)
 *
 * @param {any} inst
 * @returns {'eq' | 'fut' | 'ct'}
 */
function _searchBucket(inst) {
  if (inst.t === 'EQ' || inst.t === '') return 'eq';
  if (inst.t === 'FUT') return 'fut';
  return 'ct';
}

export async function searchByPrefix(prefix, limit = 12) {
  await loadInstruments();
  if (!_byTradingsymbol) return [];
  const p = String(prefix || '').toUpperCase();
  if (!p) return [];

  // Bucket 1: virtual roots from the seeded MCX + CDS root maps.
  // Injected before real instrument rows so the operator can pick
  // GOLD / GOLD_NEXT at the top without scrolling past all contracts.
  const virt = await _collectVirtualRoots(p);

  const buckets = { eq: [], fut: [], ct: [] };
  const cap = limit * 3;
  // 2026-12 perf fix: binary search `_tradingsymbolsSorted`/`_symOrder` for
  // the (small) set of symbols matching the prefix — `_matchingArrivalIndices`
  // — instead of a linear O(n) `.startsWith()` scan of the full instrument
  // Map (~133k+ rows post the BFO/BCD/NCO exchange-registry widening) on
  // every keystroke. The result is restored to original Map ARRIVAL order
  // before bucketing, so the early-break below visits candidates in the
  // EXACT SAME order the old linear scan did, producing the identical
  // subset+order for every prefix, cap-overflow included.
  const arrivalIdx = _matchingArrivalIndices(p);
  let total = 0;
  for (const idx of arrivalIdx) {
    if (total >= cap) break;
    const sym = _tradingsymbolsByArrival[idx];
    const inst = _byTradingsymbol.get(sym);
    buckets[_searchBucket(inst)].push(inst);
    total++;
  }
  // Sort real futures by expiry ascending (nearest-month first) so the
  // front-month contract appears at the top of each family group.
  buckets.fut.sort((a, b) => (a.x || '').localeCompare(b.x || ''));
  // Order: virtual roots → real futures (nearest first) → equities/ETFs → options.
  // Operator spec (2026-07-03): "virtual root → NEXT → real futures → equity/ETF → options".
  return [...virt, ...buckets.fut, ...buckets.eq, ...buckets.ct].slice(0, limit);
}

/** List option contracts for an underlying + type (CE/PE). Returns sorted by expiry then strike. */
export function listOptions(underlying, type) {
  if (!_byUnderlyingType) return [];
  const rows = _byUnderlyingType.get(`${underlying.toUpperCase()}|${type}`) || [];
  return rows.slice().sort((a, b) => {
    if (a.x !== b.x) return (a.x || '').localeCompare(b.x || '');
    return (a.k || 0) - (b.k || 0);
  });
}

/** List futures contracts for an underlying. */
export function listFutures(underlying) {
  if (!_byUnderlyingType) return [];
  return (_byUnderlyingType.get(`${underlying.toUpperCase()}|FUT`) || [])
    .slice().sort((a, b) => (a.x || '').localeCompare(b.x || ''));
}

/**
 * Returns the F&O lot size for a stock/index that has option contracts
 * listed. Reads from the nearest-expiry CE contract on the underlying.
 * Falls back to the FUT contract when no CE is available. Returns 0
 * when the symbol is NOT an option underlying — caller treats that as
 * "this holding is not F&O-eligible".
 *
 * Use case: the Holdings grid colour-codes rows where the stock is an
 * F&O underlying so the operator can spot opportunities to write
 * covered calls / cash-secured puts. A second colour highlights rows
 * where the held qty is ≥ one lot, meaning the operator could write a
 * covered call against the position right now.
 */
export function getOptionUnderlyingLot(tradingsymbol) {
  if (!_byUnderlyingType) return 0;
  const sym = String(tradingsymbol || '').toUpperCase();
  if (!sym) return 0;
  // Try CE first — most underlyings have both CE + PE, picking CE keeps
  // the lookup deterministic.
  const ceRows = _byUnderlyingType.get(`${sym}|CE`);
  if (ceRows && ceRows.length) {
    return Number(ceRows[0].ls || 0);
  }
  // Index futures (NIFTY, BANKNIFTY) — no spot equity, just FUT contract.
  // Used when the holding symbol IS an index like NIFTY 50.
  const futRows = _byUnderlyingType.get(`${sym}|FUT`);
  if (futRows && futRows.length) {
    return Number(futRows[0].ls || 0);
  }
  return 0;
}

/** Nearest upcoming expiry for an underlying+type. Returns YYYY-MM-DD or null. */
export function nearestExpiry(underlying, type) {
  const rows = listOptions(underlying, type);
  if (rows.length === 0) return null;
  const today = _todayIST();
  for (const r of rows) {
    if (r.x >= today) return r.x;
  }
  return rows[rows.length - 1].x;
}

/** List distinct expiries available for an underlying+type (sorted, today-onward in IST). */
export function listExpiries(underlying, type) {
  const rows = listOptions(underlying, type);
  const today = _todayIST();
  const set = new Set();
  for (const r of rows) if (r.x && r.x >= today) set.add(r.x);
  return Array.from(set).sort();
}

/** List strikes for an underlying+type+expiry (sorted). */
export function listStrikes(underlying, type, expiry) {
  if (!_byUnderlyingType) return [];
  const rows = _byUnderlyingType.get(`${underlying.toUpperCase()}|${type}`) || [];
  const strikes = rows.filter(r => r.x === expiry).map(r => r.k).filter(k => k != null);
  return Array.from(new Set(strikes)).sort((a, b) => a - b);
}

/** Find the option contract matching underlying+type+strike+expiry. */
export function findOption(underlying, type, strike, expiry) {
  if (!_byUnderlyingType) return null;
  const rows = _byUnderlyingType.get(`${underlying.toUpperCase()}|${type}`) || [];
  return rows.find(r => r.k === strike && r.x === expiry) || null;
}

/** Find the future contract for an underlying (nearest expiry).
 *
 *  MCX rows (`r.e === 'MCX'`) use `isMcxFutureStillCurrent` (dateFormat.js)
 *  — a contract stays the front-month through its own entire expiry day
 *  and the closed overnight window, rolling only after the next trading
 *  day's 08:00 IST open (2026-10-23 fix: this used to roll at bare
 *  midnight of the expiry date via `r.x > today`, disagreeing with the
 *  backend's `list_active_futures`/`is_mcx_future_still_current`, shipped
 *  2026-10-16, which keeps the expiring contract current through that
 *  whole window — causing the Snapshot/NavStrip spot basis to flip
 *  depending on which contract last ticked).
 *
 *  Non-MCX rows (NFO, CDS) keep the original plain `r.x > today` compare
 *  unchanged — the backend's freeze rule is MCX-only by design.
 *
 *  Falls back to the last row only when all rows are expired —
 *  instrument-cache lag; caller should show a stale warning in that case.
 */
export function findNearestFuture(underlying) {
  const rows = listFutures(underlying);
  if (rows.length === 0) return null;
  const today = _todayIST();
  for (const r of rows) {
    const current = r.e === 'MCX' ? isMcxFutureStillCurrent(r.x) : r.x > today;
    if (current) return r;
  }
  return rows[rows.length - 1];
}

/** Find the equity instrument for a symbol. */
export function findEquity(symbol) {
  const inst = getInstrument(symbol);
  if (inst && inst.t === 'EQ') return inst;
  return null;
}

/** Returns true if the given underlying has option contracts. */
export function hasOptions(underlying) {
  if (!_byUnderlyingType) return false;
  return _byUnderlyingType.has(`${underlying.toUpperCase()}|CE`)
      || _byUnderlyingType.has(`${underlying.toUpperCase()}|PE`);
}

/** Returns true if the given underlying has futures. */
export function hasFutures(underlying) {
  if (!_byUnderlyingType) return false;
  return _byUnderlyingType.has(`${underlying.toUpperCase()}|FUT`);
}

/** Returns true if the given underlying has options OR futures (any F&O coverage). */
export function hasFNO(underlying) {
  return hasOptions(underlying) || hasFutures(underlying);
}
