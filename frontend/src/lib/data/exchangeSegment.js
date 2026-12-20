/**
 * exchangeSegment.js — one shared "which segment does this exchange code
 * belong to" classifier, derived from `$lib/generated/exchanges.json`
 * (itself generated from the backend's canonical `backend/shared/
 * exchanges.py` registry via `scripts/generate_exchange_artifacts.py`).
 *
 * Before this module existed, `marketHours.js`'s `segmentOpenForExchange()`
 * and `OrderTicket.svelte`'s `_mktOpenForExchange()` each hand-wrote the
 * identical 8-exchange if/else chain (MCX/NCO -> commodity,
 * NFO/NSE/BSE/BFO/CDS/BCD -> equity, anything else -> unknown), with a
 * comment in marketHours.js explicitly defending the duplication because
 * an e2e spec regex-matched `_mktOpenForExchange`'s literal source text.
 * That defense predates the exchanges.json registry (2026-12-09) and is
 * now stale — the registry is the actual single source of truth the two
 * copies were always meant to mirror by hand ("keep the two mapping
 * tables in sync by hand if the backend's table ever changes", the exact
 * drift risk this module removes). The three pinning tests that asserted
 * the old literal branches were rewritten in lockstep with this change —
 * see `order_ticket_market_badge_and_error_toast.spec.js`,
 * `marketOpenStoreConsolidation.test.js` and `mcx_dst_aware_close_time.spec.js`.
 *
 * `segmentForExchange()` is the pure classifier (string in, label or null
 * out). It does NOT decide what a segment label means operationally
 * (open/closed, which poll to call) — that translation stays at each call
 * site (`marketHours.js:segmentOpenForExchange`), since different callers
 * need different things from "which segment is this" (a boolean here, a
 * vocabulary of 'derivatives'/'commodities' elsewhere, etc).
 */

import exchangeRegistry from '$lib/generated/exchanges.json';

const _COMMODITY_SET = new Set(exchangeRegistry.commodity_exchanges);
const _ALL_SET = new Set(exchangeRegistry.all_exchanges);

/**
 * Classifies an already-uppercased exchange code into its registry
 * segment. Mirrors the backend's `segment_for_exchange()` /
 * `_EXCHANGE_TO_SEGMENT` convention exactly: an exchange not in the
 * registry at all resolves to `null` ("unknown"), never a guessed
 * default — callers that need a fail-closed boolean (e.g. "is this
 * segment open") must treat `null` as closed/false themselves, the same
 * "never wrongly allow" rule the pre-existing per-site functions already
 * encoded.
 *
 * @param {string} exch — already-uppercased exchange code (e.g. 'MCX')
 * @returns {'commodity' | 'equity' | null}
 */
export function segmentForExchange(exch) {
  if (_COMMODITY_SET.has(exch)) return 'commodity';
  if (_ALL_SET.has(exch)) return 'equity';
  return null;
}

const _RANK = new Map(exchangeRegistry.all_exchanges.map((c, i) => [c, i]));

/**
 * Priority rank of an exchange (registry order; lower wins, MCX before NCO).
 * The one SSOT used by anchorQuoteKey, instruments and symbolStoreArbitration.
 * Case-insensitive and null-safe. An unknown / blank exchange ranks LAST
 * (`all_exchanges.length`), never ahead of a registered one.
 *
 * @param {string | null | undefined} exch
 * @returns {number}
 */
export function exchangeRank(exch) {
  const r = _RANK.get(String(exch || '').toUpperCase());
  return r === undefined ? _RANK.size : r;
}

/** True when `exch` is a registered exchange code. */
export function isKnownExchange(exch) {
  return _RANK.has(String(exch || '').toUpperCase());
}

const _FO_EXCH_SET = new Set(exchangeRegistry.fo_exchanges);

/** True when `exch` is a registry F&O exchange (NFO/BFO/CDS/BCD/MCX/NCO). */
export function isFOExchange(exch) {
  return _FO_EXCH_SET.has(String(exch || '').toUpperCase());
}

// Exchanges whose futures roll through a virtual continuous root (CRUDEOIL,
// GOLD, USDINR -> front/next contract). Derived from the registry as the
// PRIMARY exchange of the commodity and currency demotion classes
// (MCX of MCX/NCO, CDS of CDS/BCD) — the registry does not yet carry an
// explicit virtual-root flag, and rootOf.js only builds root maps for these
// two, so NCO/BCD are deliberately excluded until it does.
const _VIRTUAL_ROOT_SET = new Set(
  (exchangeRegistry.demotion_classes || [])
    .filter((cls) => cls.some((c) => _COMMODITY_SET.has(c)) || cls.some((c) => (exchangeRegistry.currency_hours_exchanges || []).includes(c)))
    .map((cls) => cls[0]),
);

/** True when `exch` uses virtual-root contracts (MCX, CDS). Case-insensitive, null-safe. */
export function usesVirtualRoot(exch) {
  return _VIRTUAL_ROOT_SET.has(String(exch || '').toUpperCase());
}
