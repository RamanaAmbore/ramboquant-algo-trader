/**
 * Pure helpers for updating the _underlyingQuotes map on the derivatives page.
 * Kept separate so they can be unit-tested without importing the Svelte component.
 */

import { sessionBoundaryMs } from './symbolStoreArbitration.js';

/** A book row's own settlement close, or null (0 = unknown). */
export function rowPrevClose(/** @type {any} */ row) {
  return row?.prev_close > 0 ? row.prev_close : null;
}

/**
 * A cached entry whose `prev_close` was not fetched in the current session loses
 * it (and `day_pct`); `ltp` stays.
 *
 * @template {Record<string, any>} T
 * @param {T} entry
 * @param {number} boundaryMs
 * @returns {T}
 */
export function blankPriorSessionQuote(entry, boundaryMs) {
  if (Number(entry?.close_at) >= boundaryMs) return entry;
  return { ...entry, prev_close: 0, day_pct: null };
}

/**
 * Returns a new quotes map with `root`'s ltp updated to `ltp`.
 * No-ops if root not in quotes or ltp is not a finite positive number.
 * @param {Record<string, {ltp: number, day_pct: number|null, prev_close: number, ltp_at?: number, close_at?: number, quote_key?: string}>} quotes
 * @param {string} root
 * @param {number|null|undefined} ltp
 * @returns {Record<string, {ltp: number, day_pct: number|null, prev_close: number, ltp_at?: number, close_at?: number, quote_key?: string}>}
 */
export function applyUnderlyingTickLtp(quotes, root, ltp) {
  if (!(root in quotes)) return quotes;
  const v = Number(ltp);
  if (!Number.isFinite(v) || v <= 0) return quotes;
  if (quotes[root].ltp === v) return quotes;  // same LTP — no $state write needed
  // `ltp_at` (2026-12-14, Fix A sibling): a genuine new tick value is a
  // fresh observation — stamp it the same way buildUnderlyingQuoteUpdate
  // stamps a genuinely-refreshed poll response, so pickUnderlyingSpot's
  // tier-3 age gate (resolveUnderlying.js) has a timestamp to read
  // regardless of which path (poll or tick) last updated this root.
  return { ...quotes, [root]: { ...quotes[root], ltp: v, ltp_at: Date.now() } };
}

/**
 * Build the merged underlyingSpotStore quote map from a batchQuote response,
 * guarding against two races that a plain object-spread merge doesn't:
 *
 *   1. Zero-value guard — a missing/zero broker row for a root must not
 *      clobber a previously-good ltp/prev_close for that root. batchQuote
 *      can return ltp=0 for a transiently-unavailable instrument; blindly
 *      writing that through blanks a cell that was showing a real price.
 *
 *   2. Per-root ordering guard — a batchQuote request can resolve AFTER a
 *      newer live tick has already been applied via patchUnderlyingSpot
 *      (SSE ticks arrive at WebSocket speed; the poll round-trip can take
 *      longer). Detected via `lastTickAt[root] > reqStartedAt`: if a tick
 *      for this root landed after this request started, the response's
 *      ltp is older than what's already on screen — discard the
 *      response's ltp specifically, but still let prev_close/day_pct
 *      update from it (those aren't tick-driven, so there's no fresher
 *      value to protect).
 *
 * When either guard keeps the previous ltp, day_pct is recomputed from
 * the KEPT ltp against the response's close — the broker's own
 * change_pct/change_percent field is relative to the ltp we just
 * discarded and would be wrong paired with the kept value.
 *
 * Returns the full merged map (previous quotes spread + this batch's
 * updates) — callers assign the return value directly as the new store
 * state; no separate `{...prev, ...next}` merge step needed.
 *
 * @param {Array<{ root: string, quoteKey: string }>} pairs
 * @param {any[]} items - batchQuote response items
 * @param {Record<string, { ltp: number, day_pct: number|null, prev_close: number, ltp_at?: number, close_at?: number, quote_key?: string }>} prevQuotes
 * @param {Record<string, number>} lastTickAt - root → epoch-ms of last patchUnderlyingSpot apply
 * @param {number} reqStartedAt - epoch-ms captured before the batchQuote await
 * @returns {Record<string, { ltp: number, day_pct: number|null, prev_close: number, ltp_at?: number, close_at?: number, quote_key?: string }>}
 */
export function buildUnderlyingQuoteUpdate(pairs, items, prevQuotes, lastTickAt, reqStartedAt) {
  return buildUnderlyingQuoteUpdateWithMeta(pairs, items, prevQuotes, lastTickAt, reqStartedAt).quotes;
}

/**
 * Fix A (2026-12-14 live incident — "underlyingSpotStore re-stamps a stale
 * value's freshness timestamp even when the underlying quote did NOT
 * actually update"): the full merge, PLUS which roots were GENUINELY
 * refreshed by this response (vs. carried forward unchanged). Extracted
 * from `buildUnderlyingQuoteUpdate` (kept as a thin wrapper over this, same
 * signature, same bare-map return — every existing caller/test is
 * unaffected) so `loadUnderlyingSpots` can tell the two apart: a root whose
 * quote key came back MISSING from the response entirely, or whose `ltp`
 * was zero/unusable and fell back to a previously-good KEPT value, must
 * NOT have its Tier-2 cache entry re-stamped as fresh — that re-stamp is
 * exactly what let a stale value survive indefinitely (the synthetic
 * `MCX:${root}` stub and an expired `<CONTRACT>__ANCHOR` key both "quote
 * will silently miss" forever, per this file's own existing comments).
 *
 * A root counts as refreshed whenever its quote key WAS present in the
 * response AND we did not fall back to a kept ltp due to the zero-value
 * guard specifically. A kept-due-to-the-ordering-race case (`staleLtp`
 * with a real nonzero broker price, just older than an already-applied
 * tick) still counts as refreshed — the response's own close/day_pct
 * genuinely updated this cycle, even though ltp itself deferred to the
 * newer tick (which already re-stamps its own `ltp_at` via
 * `applyUnderlyingTickLtp`).
 *
 * `ltp_at` (new per-entry field) is stamped with `now` only on a genuine
 * refresh; a carried-forward (not-refreshed) entry keeps whatever
 * `ltp_at` it already had, so `pickUnderlyingSpot`'s tier-3 age gate
 * (resolveUnderlying.js) can tell how old the LIVE `_quotes[root].ltp`
 * really is, independent of persistentCache's own Tier-2 TTL bookkeeping.
 *
 * @param {Array<{ root: string, quoteKey: string }>} pairs
 * @param {any[]} items
 * @param {Record<string, { ltp: number, day_pct: number|null, prev_close: number, ltp_at?: number, close_at?: number, quote_key?: string }>} prevQuotes
 * @param {Record<string, number>} lastTickAt
 * @param {number} reqStartedAt
 * @param {number} [now] - epoch-ms to stamp a genuine refresh with; defaults to Date.now() (injectable for tests)
 * @returns {{
 *   quotes: Record<string, { ltp: number, day_pct: number|null, prev_close: number, ltp_at?: number, close_at?: number, quote_key?: string }>,
 *   refreshed: Set<string>,
 * }}
 */
export function buildUnderlyingQuoteUpdateWithMeta(pairs, items, prevQuotes, lastTickAt, reqStartedAt, now = Date.now()) {
  /** @type {Record<string, any>} */
  const byKey = {};
  for (const it of items || []) {
    if (!it?.exchange || !it?.tradingsymbol) continue;
    byKey[`${it.exchange}:${it.tradingsymbol}`] = it;
  }

  const next = { ...(prevQuotes || {}) };
  const refreshed = /** @type {Set<string>} */ (new Set());
  for (const { root, quoteKey } of pairs || []) {
    const q = byKey[quoteKey];
    // Missing from the response entirely — the confirmed bug trigger.
    // `next[root]` keeps whatever was already there (no write at all,
    // same as before this fix); it is never added to `refreshed`.
    if (!q) continue;

    // Values are never carried across a contract change (front-month roll).
    const stored = (prevQuotes || {})[root];
    const prev = stored?.quote_key && stored.quote_key !== quoteKey ? undefined : stored;
    const rawLtp   = Number(q.ltp   ?? q.last_price ?? 0);
    const rawClose = Number(q.close ?? q.ohlc?.close ?? 0);

    // Ordering guard: a tick applied after this request started makes
    // this response's ltp stale, regardless of whether it's nonzero.
    const staleLtp = (Number(lastTickAt?.[root]) || 0) > (Number(reqStartedAt) || 0);
    // Zero-value guard: a missing/zero broker row must not clobber a
    // previously-good ltp.
    const zeroLtp  = !(rawLtp > 0);

    let ltp = rawLtp;
    let kept = false;
    if ((staleLtp || zeroLtp) && prev?.ltp > 0) {
      ltp  = prev.ltp;
      kept = true;
    }

    let close = rawClose;
    let closeAt = rawClose > 0 ? now : undefined;
    const carryOk = prev?.close_at == null || prev.close_at >= sessionBoundaryMs(now);
    if (!(rawClose > 0)) {
      close = prev?.prev_close > 0 && carryOk ? prev.prev_close : 0;
      closeAt = close > 0 ? prev?.close_at : undefined;
    }

    let pct = null;
    if (!(ltp > 0)) {
      pct = null; // no price: never -100%
    } else if (kept) {
      // Broker's change_pct/change_percent is relative to the ltp we
      // just discarded — recompute from the kept ltp instead.
      pct = close > 0 && ltp > 0 ? ((ltp - close) / close) * 100 : null;
    } else if (q.change_pct != null) {
      pct = Number(q.change_pct);
    } else if (q.change_percent != null) {
      pct = Number(q.change_percent);
    } else if (close > 0 && ltp > 0) {
      pct = ((ltp - close) / close) * 100;
    }

    /** @type {{ ltp: number, day_pct: number|null, prev_close: number, ltp_at?: number, close_at?: number, quote_key?: string }} */
    const entry = { ltp, day_pct: pct, prev_close: close, quote_key: quoteKey };
    if (closeAt != null) entry.close_at = closeAt;
    if (zeroLtp && kept) {
      // Not a genuine refresh — still carrying forward the old ltp.
      // Preserve its real age; never re-stamp it as current.
      if (prev?.ltp_at != null) entry.ltp_at = prev.ltp_at;
    } else {
      refreshed.add(root);
      entry.ltp_at = now;
    }
    next[root] = entry;
  }
  return { quotes: next, refreshed };
}
