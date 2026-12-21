/**
 * staleReasons.js - the derivatives page's contribution to the shared `S@HH:MM`
 * badge (data/staleSignal.js). Existing signals only: the strategy fetch
 * failing (last-known-good) or restored from an expired cache, the backend
 * flagging a spot / leg quote as served 'cached', and the spot tick going
 * quiet while its segment is open.
 */

/**
 * @param {{
 *   stratFails: number, goodAt: number|null, hydratedStale: boolean,
 *   strategy: any, spotTickStale: boolean, spotTickTs: number|null,
 * }} p
 * @returns {import('../data/staleSignal.js').StaleReason[]}
 */
export function derivStaleReasons({ stratFails, goodAt, hydratedStale, strategy, spotTickStale, spotTickTs }) {
  /** @type {import('../data/staleSignal.js').StaleReason[]} */
  const out = [];
  const good = goodAt && goodAt > 0 ? goodAt : null;
  if (stratFails > 0) out.push({ key: 'strategy', label: 'Strategy', since: good, note: 'retrying' });
  else if (hydratedStale) out.push({ key: 'strategy', label: 'Strategy', since: good, note: 'cached copy, refreshing' });
  const cachedQuote = strategy?.spot_source === 'cached'
    || (strategy?.legs ?? []).some((/** @type {any} */ l) => l?.ltp_source === 'cached');
  if (cachedQuote) out.push({ key: 'spot', label: 'Quotes', since: null, note: 'served from last good' });
  if (spotTickStale) out.push({ key: 'spot', label: 'Spot', since: spotTickTs && spotTickTs > 0 ? spotTickTs : null, note: 'tick frozen' });
  return out;
}
