// Builds a `${exchange}:${symbol}` quote key for an ANCHOR contract using the
// anchor's OWN exchange, never the front-month's. Since the 2026-12-09
// registry widening NCO shares tradingsymbols with MCX (GOLD27FEBFUT); the
// NCO quote is dead, so a mis-keyed `NCO:GOLD27FEBFUT` request poisons
// symbolStore. Pure so it is unit-testable.
import exchangeRegistry from '$lib/generated/exchanges.json';

const _RANK = new Map(exchangeRegistry.all_exchanges.map((c, i) => [c, i]));
const _rank = (e) => (_RANK.has(e) ? _RANK.get(e) : _RANK.size);

/**
 * Best-priority exchange (registry order; MCX before NCO) among `exchanges`,
 * else `fallback`.
 * @param {string[] | null | undefined} exchanges
 * @param {string} [fallback]
 */
export function pickAnchorExchange(exchanges, fallback = 'MCX') {
  const list = (exchanges || []).map((e) => String(e || '').toUpperCase()).filter(Boolean);
  if (list.length === 0) return fallback;
  return list.reduce((a, b) => (_rank(b) < _rank(a) ? b : a));
}

/**
 * @param {string} anchor tradingsymbol
 * @param {string[] | null | undefined} exchanges every exchange the symbol trades on
 * @param {string} [fallback]
 */
export function anchorQuoteKey(anchor, exchanges, fallback = 'MCX') {
  return `${pickAnchorExchange(exchanges, fallback)}:${anchor}`;
}
