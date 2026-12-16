// quoteGuard.js — decides whether a /api/quote response may replace the depth
// ladder's last good quote (2026-12-16 audit 3A). Any truthy object used to be
// accepted, so a backend `ltp: 0` + empty-depth reply blanked the ladder and
// pushed zeros into the ticket's `_lastQuote` (auto-fill then found no price).

export const QUOTE_STALE_AFTER_MS = 10_000;

/**
 * @param {any} r  parsed GET /api/quote/ body
 * @returns {boolean} true only for a real, live quote
 */
export function quoteIsUsable(r) {
  if (!r || typeof r !== 'object') return false;
  if (r.error || r.stale === true) return false;
  const ltp = Number(r.ltp);
  const depth = (r.depth_buy?.length || 0) + (r.depth_sell?.length || 0);
  if (!(ltp > 0) && depth === 0) return false;
  return true;
}

/**
 * Error label for a rejected poll. Short (UI-banner convention). Once the
 * last good quote is older than QUOTE_STALE_AFTER_MS the label says so.
 * @param {any} r
 * @param {number} lastGoodAt  epoch ms of the last good quote (0 = none)
 * @param {number} now
 */
export function rejectedQuoteLabel(r, lastGoodAt, now = Date.now()) {
  const aged = lastGoodAt > 0 && now - lastGoodAt > QUOTE_STALE_AFTER_MS;
  if (aged) return 'stale quote';
  if (r && typeof r === 'object' && r.error) return String(r.error).slice(0, 30);
  return 'no quote';
}
