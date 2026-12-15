/**
 * rootSpotCache.js — pure helpers extracted from portfolioStore.svelte.js so
 * they are importable by Vitest (the store has top-level runes) and tested
 * as the REAL functions, never a hand-copied mirror.
 */

/** Shared empty-cache constant — returned (not a fresh `{}`) when there are
 *  no position rows, so repeated no-position ticks also stay reference-stable. */
export const EMPTY_ROOT_SPOT_CACHE = /** @type {Record<string, number>} */ ({});

/**
 * Pure builder for the per-root underlying-spot cache. Extracted from the
 * `_rootSpotCache` $derived.by body so (a) the reference-stability logic
 * is unit-testable (portfolioStore.svelte.js has top-level $state/$derived
 * calls and can't be imported directly by this project's Vitest config —
 * tests import this real function) and (b) it's reusable without duplicating the
 * isFOSymbol/decompose wiring.
 *
 * 2026-10 perf fix (Defect 2): `_tick` bumps at 4Hz on ANY symbol's SSE
 * tick, not just roots this cache cares about. Before this fix, every
 * bump rebuilt a BRAND-NEW `{}` object even when every resolved root's
 * spot value was unchanged — `_posTier2`/`_posAgg`/`_portfolio` all read
 * `_rootSpotCache` by reference (directly or transitively), so Svelte's
 * dependency tracking saw a "changed" value on every tick and recomputed
 * the whole positions chain at 4Hz regardless of relevance. Returning the
 * SAME `prev` reference when nothing actually changed lets Svelte's
 * equality check skip invalidating those downstream deriveds.
 *
 * @param {any[] | null | undefined} posRows
 * @param {(sym: string) => boolean} isFO
 * @param {(sym: string) => { root: string | null }} decompose
 * @param {(root: string, anchorTs?: string|null) => number} getSpot
 * @param {Record<string, number>} prev
 * @returns {Record<string, number>}
 */
export function computeRootSpotCache(posRows, isFO, decompose, getSpot, prev) {
  if (!posRows) return EMPTY_ROOT_SPOT_CACHE;
  const next = /** @type {Record<string, number>} */ ({});
  // 2026-12-14 determinism fix (Fix 2 of the Exp P&L flicker investigation):
  // Pass 1 picks ONE anchor row per root, independent of `posRows`' own
  // iteration order. The pre-fix single-pass loop used whatever row for a
  // root happened to be encountered FIRST — if that row was a future
  // (`underlying_anchor_contract` always null on a future row; only option
  // rows carry a resolved anchor) while a LATER row for the SAME root was
  // an option with a real anchor, the cache would resolve against the
  // naive front-month tick instead of the real settlement-cycle contract,
  // and could silently flip between the two if row order ever changed
  // between polls (e.g. a fill reordering the broker's own array). This
  // pass always prefers ANY row that carries a real anchor over one that
  // doesn't, so the SAME anchor (or the SAME absence of one) is picked for
  // a root regardless of where in `posRows` it appears.
  /** @type {Record<string, any>} */
  const anchorRowByRoot = {};
  for (const p of posRows) {
    const sym  = String(p?.tradingsymbol || p?.symbol || '').toUpperCase();
    // 2026-09 R4 post-ship audit fix: was `FO_EXCHS.has(exch)` (the old
    // exchange-set gate Commit 7 replaced everywhere else with the shared
    // `isFOSymbol` predicate) — a Groww-sourced F&O row whose adapter
    // passes `exchange` through unchanged (e.g. reporting 'NSE' for an
    // NFO contract) was excluded from this root-spot cache even though
    // Commit 7 already fixed the SAME row's `_isFO` classification two
    // tiers downstream (`_posTier2`) to use `isFOSymbol` instead —
    // completing what Commit 7 was meant to do everywhere in this file.
    if (!isFO(sym) || !sym) continue;
    const root = (decompose(sym).root || sym).toUpperCase();
    if (!root) continue;
    const hasAnchor = p?.underlying_anchor_contract != null && p.underlying_anchor_contract !== '';
    const existing = anchorRowByRoot[root];
    if (!existing || (!existing.underlying_anchor_contract && hasAnchor)) {
      // No row seen yet for this root, OR the row held so far has no
      // anchor and this one does — an anchor-bearing row ALWAYS supersedes
      // a non-anchor one, regardless of arrival order. Among several
      // anchor-bearing rows for the same root, first-one-wins (same
      // simplification the pre-fix code already had — see the 2026-12-01
      // comment below — just no longer order-dependent against a
      // NON-anchor row too).
      anchorRowByRoot[root] = p;
    }
  }
  for (const root of Object.keys(anchorRowByRoot)) {
    const p = anchorRowByRoot[root];
    // 2026-12-01 anchor-consistency fix (operator: "whatever you show
    // in payoff layover for underlying price, show it in position legs
    // of derivatives too and snapshot and other places... consistent
    // across") — when the picked row carries the backend's resolved
    // `underlying_anchor_contract` (the real settlement-cycle future —
    // wrong to assume front-month for GOLD/GOLDM/SILVER/SILVERM), price
    // off THAT contract's own live tick instead of the naive front-month
    // tick `getSpot(root)` used to resolve exclusively. SIMPLIFICATION,
    // flagged: first-anchor-row-wins, not the backend's modal-expiry
    // tie-break for the rare case of two different real expiries held on
    // the same root at once — see resolveUnderlying.js:
    // pickHeldAnchorContract's own docstring.
    const anchorTs = p?.underlying_anchor_contract
      ? String(p.underlying_anchor_contract).toUpperCase()
      : null;
    const live = getSpot(root, anchorTs);
    // Fallback order when the anchor has no live tick yet: the row's
    // own poll-frozen `underlying_ltp` (already anchor-priced by the
    // backend when `anchorTs` is set) — NEVER the front-month
    // batchQuote cache, which `getSpot` itself refuses to fall back to
    // once an `anchorTs` is passed (see pickUnderlyingSpot's docstring).
    next[root] = live > 0 ? live : (Number(p?.underlying_ltp) || 0);
  }
  // Reference-stability check (Defect 2 fix): if `next` has exactly the
  // same keys and values as `prev`, discard `next` and return `prev` so
  // the caller's $derived.by sees an UNCHANGED reference.
  const prevKeys = Object.keys(prev || {});
  const nextKeys = Object.keys(next);
  if (prevKeys.length === nextKeys.length) {
    let identical = true;
    for (const k of nextKeys) {
      if (prev[k] !== next[k]) { identical = false; break; }
    }
    if (identical) return prev;
  }
  return next;
}

/**
 * Per-account Expiry P&L map, frozen on a gap exactly like the total
 * (resolveExpPnlTotal in nav.js). On a gap cycle the per-account partial
 * sums are discarded and the last complete map is returned, so NavBreakdown's
 * per-account/TOTAL Exp P&L agrees with the frozen NavStrip pill.
 *
 * @param {boolean} hasGap
 * @param {Map<string, number>} current  this cycle's (possibly partial) map
 * @param {Map<string, number>|null} lastComplete
 * @returns {{ map: Map<string, number>, lastComplete: Map<string, number>|null }}
 */
export function resolveExpiryByAcct(hasGap, current, lastComplete) {
  if (hasGap && lastComplete) return { map: lastComplete, lastComplete };
  if (hasGap) return { map: current, lastComplete };
  return { map: current, lastComplete: new Map(current) };
}
