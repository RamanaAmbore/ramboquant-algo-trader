import { resolveVirtual } from './rootOf.js';
import { STALE_READ_MAX_MS } from './persistentCache.js';
import { anchorQuoteKey } from './anchorQuoteKey.js';
import { pickSettlementRows, sessionBoundaryMs, closeSourcePriority } from './symbolStoreArbitration.js';
import { MCX_COMMODITIES, MCX_ALL_ROOTS, MCX_AGRI_COMMODITIES, CDS_CURRENCIES } from './underlyingRoots.js';

/**
 * Resolve an underlying name to a tradeable tradingsymbol + exchange.
 *
 * Mirrors the backend `derivatives.underlying_ltp_key` /
 * `is_mcx_underlying` + `findNearestFuture` chain.
 *
 *   Indices (NIFTY, BANKNIFTY, …)    → spot tradingsymbol on NSE/BSE
 *   MCX commodities (GOLD, CRUDEOIL) → nearest expiry future
 *   CDS currencies (USDINR)           → nearest expiry future
 *   Everything else                   → NSE: <name> spot
 *
 * findNearestFut is injected so the function stays pure-data (no
 * import of instruments.js from this layer — the instruments cache
 * has a loading lifecycle the caller owns).
 *
 * @param {string} name
 * @param {((u:string) => any) | null | undefined} findNearestFut
 * @returns {{
 *   tradingsymbol: string, exchange: string, quoteKey: string,
 *   underlying_group: string, kind: 'spot'|'fut'|'mcx',
 * } | null}
 */
export function resolveUnderlying(name, findNearestFut) {
  const n = String(name || '').toUpperCase();
  if (!n) return null;
  // _NEXT virtual roots (e.g. CRUDEOIL_NEXT, USDINR_NEXT) carry the bare
  // commodity/currency root in the set lookups. Strip the suffix so we
  // match MCX_ALL_ROOTS / CDS_CURRENCIES correctly — the sets contain
  // bare roots only (CRUDEOIL, USDINR, …).
  const isNext = n.endsWith('_NEXT');
  const root = isNext ? n.slice(0, -5) : n;
  const idx = INDEX_LTP_KEY[root];
  if (idx) {
    return {
      tradingsymbol: idx.tradingsymbol,
      exchange: idx.exchange,
      quoteKey: `${idx.exchange}:${idx.tradingsymbol}`,
      underlying_group: root,
      kind: 'spot',
    };
  }
  if (MCX_ALL_ROOTS.has(root)) {
    // _NEXT means back/next-month (rootOf.js / ChartWorkspace.svelte's
    // established meaning — e.g. CRUDEOIL_NEXT → CRUDEOIL26JULFUT when
    // front-month is CRUDEOIL26JUNFUT), NOT front-month. Resolve via
    // rootOf.js's seeded two-slot map (front/back), same mechanism
    // ChartWorkspace already uses for its own _NEXT historical-data path.
    if (isNext) {
      const resolved = resolveVirtual(n, 'MCX');
      if (resolved && resolved !== n) {
        return {
          tradingsymbol: resolved,
          exchange: 'MCX',
          quoteKey: `MCX:${resolved}`,
          underlying_group: root,
          kind: 'fut',
        };
      }
      // Back-month slot not yet seeded (cold instruments cache) — fall
      // through to the front-month resolution below rather than return
      // nothing; a stale-but-present quote beats none.
    }
    const fut = findNearestFut?.(root);
    if (fut?.s && fut?.e) {
      return {
        tradingsymbol: fut.s,
        exchange: fut.e,
        quoteKey: `${fut.e}:${fut.s}`,
        underlying_group: root,
        kind: 'fut',
      };
    }
    // MCX commodity with no resolvable nearest future — fall through
    // to a stub anchor (commodity name as tradingsymbol, no live
    // quote). Better than dropping the anchor entirely: GOLDM /
    // GOLDPETAL / similar mini contracts may have option positions
    // even when MCX hasn't published a matching nearest-future
    // tradingsymbol the instruments cache can find.
    return {
      tradingsymbol: root,
      exchange: 'MCX',
      quoteKey: `MCX:${root}`,   // synthetic; quote will silently miss
      underlying_group: root,
      kind: 'mcx',
    };
  }
  if (CDS_CURRENCIES.has(root)) {
    // Same _NEXT = back-month semantics as the MCX branch above.
    if (isNext) {
      const resolved = resolveVirtual(n, 'CDS');
      if (resolved && resolved !== n) {
        return {
          tradingsymbol: resolved,
          exchange: 'CDS',
          quoteKey: `CDS:${resolved}`,
          underlying_group: root,
          kind: 'fut',
        };
      }
    }
    const fut = findNearestFut?.(root);
    if (fut?.s && fut?.e) {
      return {
        tradingsymbol: fut.s,
        exchange: fut.e,
        quoteKey: `${fut.e}:${fut.s}`,
        underlying_group: root,
        kind: 'fut',
      };
    }
    return null;
  }
  return {
    tradingsymbol: n,     // keep original (RELIANCE, NIFTY26JUNFUT, etc.)
    exchange: 'NSE',
    quoteKey: `NSE:${n}`,
    underlying_group: root,
    kind: 'spot',
  };
}

/**
 * Resolve an underlying root to the tradeable tradingsymbol used for its
 * front-month live-quote key.
 *
 * *Amended 2026-12-01 — this is no longer the final word for a HELD
 * underlying.* The prior comment here said "always front-month, uniformly,
 * never the strategy's pricing anchor contract when they differ" — that
 * was an explicit operator decision at the time, superseded by a later
 * operator instruction ("whatever you show in payoff layover for
 * underlying price, show it in position legs of derivatives too and
 * snapshot and other places... consistent across"). Front-month was itself
 * a real but WRONG contract for GOLD/GOLDM/SILVER/SILVERM, whose futures
 * trade on a wider cycle than their options. This function is still used
 * as the FALLBACK for an underlying with no held position (browsing a
 * chain/strategy) — see `resolveDisplayUnderlyingTs`, the new shared
 * resolver that prefers a held row's real `underlying_anchor_contract`
 * over this front-month fallback, and which Snapshot/Legs-anchor/NavStrip/
 * Pulse now all call instead of this function directly.
 *
 * Thin wrapper over resolveUnderlying() that always returns a usable
 * tradingsymbol string — falls back to the bare uppercased root when
 * resolveUnderlying() can't resolve (e.g. cold instruments cache, or a
 * CDS currency with no nearest future yet).
 *
 * @param {string} root
 * @param {((u:string) => any) | null | undefined} findNearestFut
 * @returns {string}
 */
export function resolveUnderlyingTradingsymbol(root, findNearestFut) {
  return resolveUnderlying(root, findNearestFut)?.tradingsymbol ?? String(root || '').toUpperCase();
}

/**
 * Held-instruments-only P.Close basis (2026-09, Commit 8) — operator-
 * confirmed scope during planning. Per CLAUDE.md's "close_price / ltp
 * invariant," a position/holding row's own `prev_close` is ALREADY the
 * backend-corrected `daily_book.ltp` value (the most recent settlement
 * snapshot — see `_override_stale_close_from_snapshot`/
 * `_override_stale_close_for_holdings`, commit 93689676) — the frontend
 * does not need to re-derive settlement data itself. This function only
 * needs to FIND the held row (if any) whose resolved tradingsymbol matches
 * the underlying's OWN front-month resolution, and prefer its already-
 * correct `prev_close` over Kite's `ohlc.close`/`quote.prev_close` (BHAV-
 * copy-sourced, documented stale overnight — see docs/reference/nav-pnl.md's "Kite
 * close_price stale overnight").
 *
 * Scope (operator-confirmed): held-instruments-only. When the underlying
 * itself is NOT held as a position or holding (a pure index, or an unheld
 * front-month future), there is no `daily_book` row for it and this
 * function does NOT attempt to derive one — it falls back to the
 * EXPLICIT, clearly-labeled `kiteClose` argument (whatever the existing
 * Kite-tick/batchQuote/anchor tier chain already resolved), tagging the
 * source so callers/tests can tell which basis was actually used.
 *
 * @param {Array<{symbol?:string, tradingsymbol?:string, prev_close?:number|string|null}>} rows
 *   combined positions + holdings rows (already normalised — e.g.
 *   `buildPositionRowFromBroker`/`buildHoldingRowFromBroker` output, whose
 *   `prev_close` is the backend-corrected value)
 * @param {string} resolvedTs - the underlying's OWN resolved front-month
 *   tradingsymbol (e.g. `resolveUnderlyingTradingsymbol(root, findNearestFut)`)
 * @param {number|null|undefined} kiteClose - the explicit Kite-sourced
 *   fallback (whatever the caller's own live-tick/batchQuote/anchor tier
 *   chain already produced) — used, clearly labeled, only when no held row
 *   matches
 * @returns {{ value: number|null, source: 'held'|'kite'|'none' }}
 */
export function resolveUnderlyingPrevClose(rows, resolvedTs, kiteClose) {
  const ts = String(resolvedTs || '').toUpperCase();
  if (ts) {
    const held = pickSettlementRows(rows || []).get(ts);
    if (held) return { value: held.close, source: 'held' };
  }
  const kc = Number(kiteClose);
  if (kc > 0) return { value: kc, source: 'kite' };
  return { value: null, source: 'none' };
}

/**
 * Resolve the canonical {ltp, close, pct, resolvedTs} triple for one
 * underlying — the SAME LTP/Chg%/P.Close derivation the derivatives
 * Snapshot grid's `{#each}` already computes inline for every row
 * (`undLive` first, `underlyingQuotes` fallback, then the
 * held-instruments-only P.Close override via `resolveUnderlyingPrevClose`).
 * Extracted as a pure, reusable function (2026-10-18, operator: "legs
 * should be in sync with [positions]... use the same reusable code based
 * for data for both positions and legs") so a second consumer — the
 * Legs grid's underlying-anchor row — can derive an identical spot/close/
 * change% triple for the selected underlying without re-deriving or
 * duplicating the tier logic. Does not mutate or read Svelte reactive
 * state itself; the caller passes already-read plain values.
 *
 * @param {string} underlying
 * @param {{
 *   positions: any[], holdings: any[],
 *   undLive: Record<string, {ltp: number, close: number|null}>,
 *   underlyingQuotes: Record<string, any>,
 *   findNearestFuture: ((u: string) => any) | null,
 *   decomposeSymbol?: ((sym: string) => { root: string|null }) | null,
 *   contract?: string|null,
 * }} opts `contract` pins the contract to show (the strategy's pricing future,
 *   issue 186); like a held anchor it never falls back to the front-month quote.
 * @returns {{ ltp: number|null, close: number|null, pct: number|null, resolvedTs: string, exchange: string }}
 */
export function resolveUnderlyingSpotTriple(underlying, { positions, holdings, undLive, underlyingQuotes, findNearestFuture, decomposeSymbol, contract = null }) {
  const _q = underlyingQuotes?.[underlying];
  const _live = undLive?.[underlying];
  const resolved = resolveUnderlying(underlying, findNearestFuture);
  // 2026-12-01 anchor-consistency fix (operator: "whatever you show in
  // payoff layover for underlying price, show it in position legs of
  // derivatives too and snapshot and other places... consistent
  // across") — when `decomposeSymbol` is injected AND a held position/
  // holding row for this underlying carries the backend's resolved
  // `underlying_anchor_contract` (the REAL settlement-cycle future, e.g.
  // GOLD's Feb future anchoring a Dec option — see
  // resolveDisplayUnderlyingTs's own docstring for why naive front-month/
  // same-month is wrong for GOLD/GOLDM/SILVER/SILVERM), resolve against
  // THAT contract instead of the naive front-month resolution below.
  // `decomposeSymbol` is optional (omitted callers keep the exact prior
  // front-month-only behaviour — see this function's own Vitest suite).
  const pinned = String(contract || '').toUpperCase();
  const resolvedTs = pinned ? pinned : decomposeSymbol
    ? resolveDisplayUnderlyingTs(underlying, [...(positions || []), ...(holdings || [])], decomposeSymbol, findNearestFuture)
    : (resolved?.tradingsymbol ?? resolveUnderlyingTradingsymbol(underlying, findNearestFuture));
  // 2026-12-11 fix: `exchange` must describe the SAME contract `resolvedTs`
  // just resolved to — it was previously always taken from `resolved`, the
  // independent naive front-month resolution, even when `resolvedTs` itself
  // took the anchor-contract path a few lines above. The two could disagree
  // (e.g. the naive resolver failing to find anything while a held row's
  // real anchor still resolved fine), and derivatives/+page.svelte's
  // `_anchorIsTradable()` gates its click-to-trade affordance on this exact
  // `exchange` value — a wrong/empty exchange silently made a genuinely
  // tradable anchor contract look non-tradable. `pickHeldAnchorContract()`
  // only ever returns a non-null anchor for an MCX option row (see
  // positions.py:_enrich_position_greeks — `underlying_anchor_contract` is
  // MCX-option-only), so the anchor path is unconditionally MCX.
  const heldAnchor = decomposeSymbol
    ? pickHeldAnchorContract(underlying, [...(positions || []), ...(holdings || [])], decomposeSymbol)
    : null;
  const exchange = heldAnchor ? 'MCX' : (resolved?.exchange ?? '');
  // 2026-12-14 fix (sibling of the 2026-12-11 `exchange` fix above) —
  // `underlyingQuotes[underlying]` (`_q`) is ALWAYS a front-month batch
  // quote, keyed by the bare root. When `heldAnchor` names a real anchor
  // that DIFFERS from front-month (e.g. GOLD's Feb future anchoring a Dec
  // option), `_q` is a DIFFERENT CONTRACT's price — falling back to it here
  // while `resolvedTs`/`exchange` already name the anchor would show one
  // contract's price under another contract's label (confirmed value/label
  // mismatch — see this function's own Vitest suite). Only fall back to the
  // front-month batch quote when there is no anchor to disagree with (an
  // unheld/browsing-only underlying, where `resolvedTs` IS the front-month
  // symbol `_q` was quoted for). When `heldAnchor` is set and `_live` (the
  // caller's own anchor-aware live-tick map, e.g. `_undLive` in
  // derivatives/+page.svelte) has nothing yet, `ltp`/`kiteClose` stay null —
  // a genuine "no tick on the real anchor yet" state (loading/unavailable
  // for the caller to surface), never a silent substitution.
  const frontQuoteOk = !heldAnchor && !pinned && _q;
  const ltp = _live ? _live.ltp : (frontQuoteOk ? Number(_q.ltp) : null);
  const kiteClose = _live ? _live.close : (frontQuoteOk ? Number(_q.prev_close) : null);
  const close = resolveUnderlyingPrevClose([...(positions || []), ...(holdings || [])], resolvedTs, kiteClose).value;
  const pct = (ltp != null && close != null && close > 0) ? ((ltp - close) / close) * 100 : null;
  return { ltp, close, pct, resolvedTs, exchange };
}

/** Sortable month of a futures tradingsymbol ("GOLD27FEBFUT" -> 2701). */
function _futMonthKey(/** @type {string} */ sym) {
  const m = /(\d{2})(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)FUT$/.exec(sym);
  return m ? Number(m[1]) * 100 + 'JANFEBMARAPRMAYJUNJULAUGSEPOCTNOVDEC'.indexOf(m[2]) / 3 : Infinity;
}

/**
 * The anchor contract of a HELD underlying, by the backend's payoff rule
 * (`_strategy_pick_spot_anchor`): the contract month with the most held legs,
 * the nearest on a tie, mapped to that month's anchor. Never depends on row
 * order. Open rows count; closed rows only when nothing is open.
 *
 * @param {string} root
 * @param {any[]} rows - combined positions + holdings rows
 * @param {(sym: string) => { root: string|null }} decomposeSym
 * @returns {string|null} uppercased anchor tradingsymbol, or null when no
 *   held row for this root carries one
 */
export function pickHeldAnchorContract(root, rows, decomposeSym) {
  const r = String(root || '').toUpperCase();
  if (!r || !rows || !decomposeSym) return null;
  /** @typedef {{ syms: Set<string>, anchor: string }} Month */
  const open = /** @type {Map<string, Month>} */ (new Map());
  const closed = /** @type {Map<string, Month>} */ (new Map());
  const nearer = (/** @type {string} */ a, /** @type {string} */ b) =>
    (_futMonthKey(a) - _futMonthKey(b)) || a.localeCompare(b);
  for (const row of rows) {
    const sym = String(row?.tradingsymbol || row?.symbol || '').toUpperCase();
    const anchor = String(row?.underlying_anchor_contract || '').toUpperCase();
    if (!sym || !anchor) continue;
    const parts = /** @type {{ root: string|null, month?: string|null }} */ (decomposeSym(sym));
    if (String(parts?.root || '').toUpperCase() !== r) continue;
    const q = row.quantity ?? row.qty;
    const into = q != null && Number(q) === 0 ? closed : open;
    const key = parts.month || anchor;
    const m = into.get(key) ?? { syms: new Set(), anchor };
    m.syms.add(sym);
    if (nearer(anchor, m.anchor) < 0) m.anchor = anchor;
    into.set(key, m);
  }
  const pool = [...(open.size ? open : closed).values()];
  pool.sort((a, b) => (b.syms.size - a.syms.size) || nearer(a.anchor, b.anchor));
  return pool[0]?.anchor ?? null;
}

/**
 * Resolve the DISPLAY tradingsymbol for an underlying — the real anchor
 * contract when the underlying is held and the backend has resolved one
 * (`pickHeldAnchorContract`), else the existing naive front-month
 * resolution (`resolveUnderlyingTradingsymbol`) for an unheld/browsing-only
 * underlying. Shared by `resolveUnderlyingSpotTriple`, the derivatives
 * page's `_undLive`/`_prevClose`/Snapshot-row/CSV-export sites, and
 * `pulseLoad.js:collectUnderlyings` — one resolver, so every surface that
 * needs "which contract represents this underlying right now" agrees.
 *
 * @param {string} root
 * @param {any[]} rows - combined positions + holdings rows
 * @param {(sym: string) => { root: string|null }} decomposeSym
 * @param {((u:string) => any) | null | undefined} findNearestFut
 * @returns {string}
 */
export function resolveDisplayUnderlyingTs(root, rows, decomposeSym, findNearestFut) {
  const anchor = pickHeldAnchorContract(root, rows, decomposeSym);
  return anchor || resolveUnderlyingTradingsymbol(root, findNearestFut);
}

/**
 * Spot and previous close for the Payoff overlay (#186). When the strategy
 * prices off the same contract the grids show (`grid.resolvedTs`), or off no
 * anchor at all, the overlay takes the grids' own values, so LTP and CHG% are
 * identical by construction. A different anchor contract (another option
 * month) keeps its own basis: that contract's held `prev_close`, else its
 * quote close, else the strategy's.
 *
 * @param {{
 *   grid: {ltp?: number|null, close?: number|null, resolvedTs?: string}|null,
 *   anchor?: string|null, rows?: any[], anchorSpot?: number|null,
 *   anchorQuoteClose?: number|null, stratClose?: number|null,
 * }} opts
 * @returns {{ spot: number|null, prevClose: number|null }} null = not known
 */
export function resolvePayoffBasis({ grid, anchor, rows, anchorSpot, anchorQuoteClose, stratClose }) {
  const pos = (v) => (Number(v) > 0 ? Number(v) : null);
  const a = String(anchor || '').toUpperCase();
  if (!a || a === String(grid?.resolvedTs || '').toUpperCase()) {
    // The strategy's close stands in only while the grids show nothing at all.
    const spot = pos(grid?.ltp);
    return { spot, prevClose: pos(grid?.close) ?? (spot == null ? pos(stratClose) : null) };
  }
  return {
    spot: pos(anchorSpot),
    prevClose: resolveUnderlyingPrevClose(rows, a, pos(anchorQuoteClose) ?? pos(stratClose)).value,
  };
}

/**
 * Resolve a live-tick-first spot value for an underlying's pricing ANCHOR
 * contract — the shared Tier-1/Tier-2 core of the Payoff overlay's own
 * `payoffSpot` $derived.by (derivatives/+page.svelte). Extracted (2026-12-01,
 * operator: "whatever you show in payoff layover for underlying price, show
 * it in position legs of derivatives too and snapshot and other places...
 * consistent across") so every surface needing an anchor-priced spot — not
 * only the Payoff chart — resolves it through the IDENTICAL tier chain:
 *   Tier 1: a live SSE tick on the anchor contract itself.
 *   Tier 2: an already-anchor-priced fallback number (e.g. `strategy.spot`,
 *           or a position row's own poll-frozen `underlying_ltp`).
 * Returns null (never 0/NaN) when neither tier has anything — callers fall
 * through to their OWN Tier 3 (front-month) exactly as payoffSpot does.
 *
 * `getLiveLtp` is injected — this file never imports symbolStore.svelte.js
 * directly, matching this module's existing convention of injecting
 * `findNearestFut` (keeps this function pure and plain-Vitest-testable).
 *
 * @param {string|null|undefined} anchorContract - e.g. "GOLD26FEBFUT". When
 *   falsy (no anchor-cycle future — an NSE/index underlying that prices off
 *   its own cash ticker), only Tier 2 is tried.
 * @param {number|null|undefined} fallbackSpot - Tier 2 value.
 * @param {(sym: string) => number|null|undefined} getLiveLtp - e.g.
 *   `(s) => liveSnap(s)?.ltp`
 * @returns {number|null}
 */
export function resolveAnchorContractSpot(anchorContract, fallbackSpot, getLiveLtp) {
  const anchor = String(anchorContract || '').toUpperCase();
  if (anchor) {
    const v = Number(getLiveLtp?.(anchor));
    if (v > 0) return v;
  }
  const s = Number(fallbackSpot);
  if (s > 0) return s;
  return null;
}

/**
 * Resolve SymbolPanel's Chain-tab header price chip's `{ltpSym, ltp}` pair
 * (Fix A, 2026-12-14 live incident: "chain strike prices flicker to a stale
 * value for GOLD/GOLDM").
 *
 * The chip previously resolved its live price via
 * `resolveUnderlyingTradingsymbol(root, findNearestFuture)` alone — a plain
 * front-month lookup. For a MCX bimonthly-cycle commodity (GOLD/GOLDM/
 * SILVER/SILVERM, whose real futures trade on a WIDER cycle than their
 * options) that can resolve a DIFFERENT contract than the backend's own
 * real anchor/devolvement future (e.g. front-month GOLD26DECFUT vs the real
 * anchor GOLD26FEBFUT) — the chip then flips between two genuinely
 * different real prices (~₹2,100 apart on GOLD), which looks exactly like
 * "flickers to stale" even though each individual tick is correct at the
 * moment it arrived.
 *
 * This resolves through the SAME shared anchor-resolution chain the Payoff
 * chart / Legs-grid underlying-anchor row / NavStrip / Pulse already use
 * (see docs/reference/mcx-expiry.md "Real-anchor-contract display consistency", 2026-12-02): a
 * HELD position/holding's own backend-resolved `underlying_anchor_contract`
 * (`pickHeldAnchorContract`) overrides the naive front-month guess. An
 * unheld/browsing-only underlying keeps the EXACT prior front-month
 * fallback (`resolveUnderlyingTradingsymbol`).
 *
 * When a real held anchor IS resolved but has no live tick yet, `ltp` is
 * `null` rather than falling back to a front-month/bare-root tick — the
 * same "never substitute a mismatched-contract fallback" rule
 * `resolveUnderlyingSpotTriple`'s own 2026-12-14 fix already applies
 * (showing one contract's price under a different contract's label is a
 * confirmed value/label mismatch, not an acceptable approximation).
 *
 * `ltpSym` is the resolver's INTENDED symbol (the held anchor, or the
 * front-month resolution) — kept for back-compat with existing callers
 * (SymbolPanel's Chain-tab header chip) that only need "which contract are
 * we naming". `resolvedSym` (added 2026-12-14, OrderTicket LTP/Chg% parity
 * fix) is the symbol key `ltp` ACTUALLY RESOLVED FROM — in the unheld
 * branch this can differ from `ltpSym` when the front-month key had no
 * live tick yet and the bare-root key did (the backend publishes ticks
 * under both the front-month contract and the root alias — see
 * CLAUDE.md's dual-emission entries — but `close`/`day_change_pct` may be
 * populated only on the key the tick actually arrived under). A caller
 * that needs a SECOND field (e.g. Chg%) priced consistently with `ltp`
 * must read it off `resolvedSym`, never `ltpSym` — those two fields must
 * never be resolved from two independently-derived keys that can disagree.
 *
 * @param {string} root
 * @param {any[]} rows - combined positions + holdings rows
 * @param {(sym: string) => { root: string|null }} decomposeSym
 * @param {((u:string) => any) | null | undefined} findNearestFut
 * @param {(sym: string) => number|null|undefined} getLiveLtp
 * @returns {{ ltpSym: string, ltp: number|null, resolvedSym: string }}
 */
export function resolveChainHeaderChip(root, rows, decomposeSym, findNearestFut, getLiveLtp) {
  const r = String(root || '').toUpperCase();
  if (!r) return { ltpSym: r, ltp: null, resolvedSym: r };
  const heldAnchor = pickHeldAnchorContract(r, rows, decomposeSym);
  const ltpSym = heldAnchor || resolveUnderlyingTradingsymbol(r, findNearestFut);
  if (heldAnchor) {
    // Single tier (the anchor contract itself) — resolvedSym always
    // matches ltpSym here; there is no second key `ltp` could have come
    // from. When the anchor hasn't ticked yet (`ltp` resolves null), the
    // caller's own secondary-field lookup on `resolvedSym` will equally
    // find nothing under that key — consistent "unavailable", never a
    // mismatched substitution.
    return { ltpSym, ltp: resolveAnchorContractSpot(heldAnchor, null, getLiveLtp), resolvedSym: ltpSym };
  }
  const viaLtpSym = getLiveLtp?.(ltpSym);
  const ltp = viaLtpSym ?? getLiveLtp?.(r) ?? null;
  // resolvedSym tracks whichever key `ltp` actually came from, so a
  // caller's secondary-field lookup (e.g. day_change_pct) reads the SAME
  // key — never the front-month key when the value itself came from the
  // bare-root fallback, or vice versa.
  const resolvedSym = (viaLtpSym != null) ? ltpSym : r;
  return { ltpSym, ltp, resolvedSym };
}

/**
 * Filter held rows to ONLY those sharing the SAME real contract month as a
 * specific target symbol, before handing the result to
 * `pickHeldAnchorContract`/`resolveChainHeaderChip`.
 *
 * `pickHeldAnchorContract` matches on root only (all held months), which
 * suits a ROOT-LEVEL caller (e.g. SymbolPanel's Chain-tab header chip).
 *
 * A single-contract caller (e.g. an order ticket, open for ONE specific
 * symbol) has more context than that and must use it: two different real
 * expiries of the same root can resolve to two genuinely different real
 * anchor futures (2026-12-14 live incident — a CRUDEOIL Jun ticket must
 * never borrow a held CRUDEOIL Jul position's own anchor, and vice versa).
 * Since the backend's anchor-resolution rule is a pure function of a
 * contract's own real month, two rows sharing the identical nominal month
 * always share the identical real anchor — matching on `month` alone (not
 * the anchor itself, which an unheld/browsing symbol never has) is exact,
 * not a further approximation.
 *
 * @param {any[]} rows - combined positions + holdings rows
 * @param {(sym: string) => { month: string|null }} decomposeSym
 * @param {string|null} targetMonth - `decomposeSym(targetSymbol).month`;
 *   a null/empty value (equity, index, or an unparseable symbol) returns an
 *   empty array — there's no contract month to scope against, so no held
 *   row can safely be assumed to share one.
 * @returns {any[]}
 */
export function filterHeldRowsByContractMonth(rows, decomposeSym, targetMonth) {
  if (!targetMonth) return [];
  return (rows || []).filter((row) => {
    const sym = String(row?.tradingsymbol || row?.symbol || '').toUpperCase();
    if (!sym) return false;
    return decomposeSym(sym)?.month === targetMonth;
  });
}

/**
 * Sibling of `filterHeldRowsByContractMonth()` for a caller that knows its
 * target as a real ISO expiry date (`YYYY-MM-DD`) rather than a nominal
 * month token decomposed from one specific contract symbol.
 *
 * SymbolPanel's Chain-tab header chip is exactly this caller (2026-12-14
 * audit follow-up to Fix A): a whole-chain browse has no single contract
 * symbol of its own to decompose a nominal month from, but
 * `OptionChainTab`'s own `chainExpiry` `$state` IS a real ISO expiry date
 * (the instruments cache's own `.x` field) — reported up to the shell via
 * `onExpiryChange` since that state has no other outlet. ISO-date equality
 * is exact (every real expiry date is unique), so this is not a further
 * approximation on top of the month-token version — it's the same "scope
 * to the SAME real contract month" rule, expressed against a different
 * shape of target.
 *
 * @param {any[]} rows - combined positions + holdings rows
 * @param {(sym: string) => { x?: string|null } | null | undefined} getInst
 *   - e.g. `getInstrument` from `$lib/data/instruments.js`
 * @param {string|null|undefined} targetExpiryIso - a falsy value (no known
 *   selection yet, or a root mismatch) returns an empty array — same "no
 *   held row can safely be assumed to share a scope we don't have" rule
 *   `filterHeldRowsByContractMonth()` already applies.
 * @returns {any[]}
 */
export function filterHeldRowsByExpiryIso(rows, getInst, targetExpiryIso) {
  if (!targetExpiryIso) return [];
  return (rows || []).filter((row) => {
    const sym = String(row?.tradingsymbol || row?.symbol || '').toUpperCase();
    if (!sym) return false;
    return getInst?.(sym)?.x === targetExpiryIso;
  });
}

/**
 * The real underlying/devolvement future of an MCX option expiring on
 * `expiryIso`: the EARLIEST listed future of `root` whose own expiry is on or
 * after it (the backend's `resolve_mcx_option_underlying_future` rule,
 * derived purely from listed instruments — no hardcoded commodity list).
 * Returns null when it cannot be computed (cold cache, no future qualifies,
 * or the root's futures are not MCX).
 *
 * @param {string} root
 * @param {string|null|undefined} expiryIso
 * @param {(u:string) => any[]} listFuts - e.g. `listFutures`
 * @returns {string|null}
 */
export function mcxUnderlyingFutureForExpiry(root, expiryIso, listFuts) {
  if (!root || !expiryIso) return null;
  const futs = (listFuts?.(String(root).toUpperCase()) || [])
    .filter((f) => f && f.x && String(f.e || '').toUpperCase() === 'MCX');
  const hit = futs.find((f) => f.x >= expiryIso);
  return hit ? String(hit.s || hit.sym || hit.tradingsymbol || '').toUpperCase() || null : null;
}

/**
 * `resolveMcxOptionUnderlyingFuture(optSym)` — as above, for a specific
 * option tradingsymbol (reads its root `u` and expiry `x` from instruments).
 *
 * @param {string} optSym
 * @param {(s:string) => any} getInst - e.g. `getInstrument`
 * @param {(u:string) => any[]} listFuts - e.g. `listFutures`
 * @returns {string|null}
 */
export function resolveMcxOptionUnderlyingFuture(optSym, getInst, listFuts) {
  const inst = getInst?.(String(optSym || '').toUpperCase());
  if (!inst || !inst.x || !inst.u) return null;
  const t = String(inst.t || '').toUpperCase();
  if (t && t !== 'CE' && t !== 'PE') return null;
  return mcxUnderlyingFutureForExpiry(inst.u, inst.x, listFuts);
}

/**
 * THE header-chip resolver for both SymbolPanel's Chain chip and
 * OrderTicket's underlying chip (previously two near-copies with different
 * scoping and suppression). Scope is either `targetMonth` (a ticket's own
 * contract month) or `targetExpiryIso` (a chain's real expiry); held rows
 * are filtered to that scope, then `resolveChainHeaderChip` runs.
 *
 * Suppression (replaces the hardcoded GOLD/GOLDM/SILVER/SILVERM list): for an
 * OPTION scope (`optionExpiryIso` set) on an MCX root, with no held anchor,
 * the front-month fallback is shown only when it IS the option's real
 * underlying future. Otherwise the chip is blank — never a wrong price.
 *
 * @param {{
 *  root: string, rows: any[], decomposeSym: any, getInst: any,
 *  findNearestFut: any, getLiveLtp: any, listFuts?: any,
 *  targetMonth?: string|null, targetExpiryIso?: string|null,
 *  optionExpiryIso?: string|null,
 * }} a
 * @returns {{ltpSym: string|null, ltp: number|null, resolvedSym: string|null}}
 */
export function resolveScopedHeaderChip(a) {
  const root = String(a.root || '').toUpperCase();
  if (!root) return { ltpSym: null, ltp: null, resolvedSym: null };
  const rows = a.targetExpiryIso
    ? filterHeldRowsByExpiryIso(a.rows, a.getInst, a.targetExpiryIso)
    : filterHeldRowsByContractMonth(a.rows, a.decomposeSym, a.targetMonth ?? null);
  if (a.optionExpiryIso && !pickHeldAnchorContract(root, rows, a.decomposeSym)) {
    const need = mcxUnderlyingFutureForExpiry(root, a.optionExpiryIso, a.listFuts);
    if (need && need !== resolveUnderlyingTradingsymbol(root, a.findNearestFut)) {
      return { ltpSym: null, ltp: null, resolvedSym: null };
    }
  }
  return resolveChainHeaderChip(root, rows, a.decomposeSym, a.findNearestFut, a.getLiveLtp);
}

/**
 * Pure tier-order spot-picker — the CLAUDE.md-documented SSOT fallback
 * chain for underlying spot resolution (resolved front-month tradingsymbol
 * tick → bare-root tick → batchQuote cache). Extracted (2026-09, Commit 4)
 * from underlyingSpotStore.svelte.js's `getUnderlyingSpot` so it's testable
 * under plain Vitest (that file is a `.svelte.js` runes module and can't be
 * imported directly into the test harness).
 *
 * Callers inject `resolveTs` (usually `resolveUnderlyingTradingsymbol`),
 * `getSnap` (usually `getSnapshot` from symbolStore.svelte.js — a raw,
 * non-reactive Map lookup), and `quotes` (the batchQuote cache map, e.g.
 * underlyingSpotStore's `_quotes` or +page.svelte's `_underlyingQuotes`).
 *
 * @param {string} root - e.g. "CRUDEOIL", "NIFTY", "GOLD"
 * @param {(root: string, findNearestFut?: any) => string} resolveTs
 * @param {(sym: string) => { ltp?: number } | undefined | null} getSnap
 * @param {Record<string, { ltp?: number, ltp_at?: number }>} quotes
 * @param {((u:string) => any) | null | undefined} [findNearestFut]
 * @param {string|null} [anchorTs] - 2026-12-01 anchor-consistency fix: when
 *   the caller has already resolved this root's REAL held anchor contract
 *   (e.g. via `pickHeldAnchorContract`), pass it here to price off THAT
 *   contract's own live tick exclusively — `quotes[root]`/the bare-root
 *   tick are both front-month-cached and must NOT be used as a silent
 *   fallback here (that would reintroduce the exact front-month-vs-anchor
 *   mismatch this param exists to fix). Callers fall back to the held
 *   row's own poll-frozen `underlying_ltp` themselves when this returns 0
 *   (see portfolioStore.svelte.js:computeRootSpotCache).
 * @returns {number}
 */
export function pickUnderlyingSpot(root, resolveTs, getSnap, quotes, findNearestFut, anchorTs) {
  if (anchorTs) {
    return getSnap(anchorTs)?.ltp || 0;
  }
  const ts = resolveTs(root, findNearestFut);
  const tierTs = getSnap(ts)?.ltp;
  if (tierTs) return tierTs;
  const tierRoot = getSnap(root)?.ltp;
  if (tierRoot) return tierRoot;
  // Tier 3 age gate (2026-12-14, Fix A sibling): `quotes` is
  // underlyingSpotStore's own batchQuote cache (`_quotes`), a SEPARATE
  // map from the symbolStore snapshots tiers 1/2 just read above — it
  // carries no staleness enforcement of its own at THIS read site. Fix A
  // (underlyingQuoteUtils.js:buildUnderlyingQuoteUpdateWithMeta) stops a
  // MISSING quote key from falsely re-stamping `ltp_at`, but a carried-
  // forward value that somehow still reaches this tier must not be read
  // back as current forever. Gated on the SAME 7-day ceiling
  // persistentCache's own Tier-2 stale-while-revalidate path already
  // uses (`STALE_READ_MAX_MS`) — never a shorter window, which would
  // reintroduce the "NavStrip Exp P&L pill goes back to 0 after an
  // overnight absence" regression that ceiling exists to prevent. An
  // entry with no `ltp_at` at all (pre-fix cache contents, or a plain
  // test fixture) is unknown age, not stale — never gated, for
  // back-compat with every pre-existing caller of this function.
  const q = quotes?.[root];
  if (q?.ltp) {
    const at = Number(q.ltp_at);
    if (!(at > 0) || (Date.now() - at) <= STALE_READ_MAX_MS) return q.ltp;
  }
  return 0;
}

/**
 * Build a `{ ltp, close }` entry for the derivatives page's `_undLive`
 * cold-start fallback (2026-09 post-ship audit fix, D1) — extracted so the
 * fix is unit-testable (`_undLive` itself is a Svelte `$derived.by` and
 * can't be imported into plain Vitest).
 *
 * Bug this closes: the ORIGINAL cold-start fallback wrote `{ ltp: cachedLtp,
 * close: null }` unconditionally whenever a batchQuote-cached LTP existed
 * but no live tick had arrived yet. Every downstream consumer of `_undLive`
 * (Snapshot P.Close/Chg% row, its CSV export) branches on whether the
 * per-root MAP ENTRY exists at all (`_live ? _live.close : (_q ?
 * _q.prev_close : null)`), not on whether `.close` itself is usable — so a
 * non-null entry with `close: null` permanently blocked those consumers
 * from ever reaching their OWN `_q.prev_close` fallback, showing "—" for
 * P.Close/Chg% on any root with no live tick yet (e.g. an options-only
 * NIFTY/BANKNIFTY root, especially during closed hours) — violating the
 * market-close-snapshot "never blank" rule. Fix: fill `close` from the
 * SAME batchQuote cache the `ltp` came from, right here at the source,
 * instead of leaving every downstream truthy-check to patch around a null
 * it can no longer see past.
 *
 * @param {number} cachedLtp - getUnderlyingSpot()'s resolved value; caller
 *   only invokes this when `cachedLtp > 0`
 * @param {number|string|null|undefined} cachedClose - the SAME root's
 *   batchQuote-cached prev_close (e.g. `_underlyingQuotes[root]?.prev_close`)
 * @returns {{ ltp: number, close: number|null }}
 */
export function buildUndLiveFallbackEntry(cachedLtp, cachedClose) {
  const c = Number(cachedClose);
  return { ltp: cachedLtp, close: (c > 0) ? c : null };
}

/**
 * Resolve the Payoff chart's three-state spot display (Fix 1, 2026-12-14).
 *
 * `payoffSpot` (derivatives/+page.svelte) silently resolves to `undefined`
 * whenever the backend's strategy analytics fetch is stale (underlying
 * switch in flight), has failed, or genuinely has no spot for this
 * underlying — and `OptionsPayoff.svelte`'s own `{#if spot != null}` guard
 * then just hides the SPOT row with zero visual indication of WHY, making
 * "still loading" and "fetch failed" and "genuinely unavailable" all look
 * identical (a blank pill). This pure function is the single source for
 * telling those three apart, given only the signals the caller
 * (derivatives/+page.svelte) already tracks for the strategy fetch.
 *
 * Precedence — error outranks loading:
 *   `spot != null`                        → 'ready'    (nothing to show)
 *   `stratFails > 0`                      → 'error'    (a real, confirmed
 *                                             failure — shown even while a
 *                                             background retry is in
 *                                             flight; a failed fetch right
 *                                             after an underlying switch
 *                                             otherwise leaves `strategyStale`
 *                                             true forever, which would
 *                                             show "loading" indefinitely)
 *   `!hasStrategy || strategyStale`       → 'loading'  (a fetch for THIS
 *                                             underlying has never
 *                                             succeeded, or the last
 *                                             successful one belongs to a
 *                                             different underlying)
 *   otherwise                             → 'unavailable' (fetch succeeded,
 *                                             current for this underlying,
 *                                             no error recorded — the
 *                                             backend genuinely has nothing)
 *
 * Deliberately NOT keyed off an in-flight counter (e.g.
 * `_strategyInFlight`) — the routine 5s periodic refetch, or a mocked
 * always-failing endpoint's own retry, would otherwise flicker the state
 * between 'loading'/'unavailable' or 'loading'/'error' on every cycle.
 *
 * @param {{
 *   spot: number|null|undefined,
 *   stratFails?: number,
 *   hasStrategy: boolean,
 *   strategyStale: boolean,
 * }} args
 * @returns {'ready'|'loading'|'error'|'unavailable'}
 */
export function resolvePayoffSpotState({ spot, stratFails, hasStrategy, strategyStale }) {
  if (spot != null) return 'ready';
  if ((stratFails ?? 0) > 0) return 'error';
  if (!hasStrategy || strategyStale) return 'loading';
  return 'unavailable';
}

// Mirrors the backend `derivatives.underlying_ltp_key` index map.
export const INDEX_LTP_KEY = {
  NIFTY:      { tradingsymbol: 'NIFTY 50',         exchange: 'NSE' },
  BANKNIFTY:  { tradingsymbol: 'NIFTY BANK',       exchange: 'NSE' },
  FINNIFTY:   { tradingsymbol: 'NIFTY FIN SERVICE', exchange: 'NSE' },
  MIDCPNIFTY: { tradingsymbol: 'NIFTY MID SELECT', exchange: 'NSE' },
  SENSEX:     { tradingsymbol: 'SENSEX',           exchange: 'BSE' },
  BANKEX:     { tradingsymbol: 'BANKEX',           exchange: 'BSE' },
};

// Root sets live in underlyingRoots.js (one shared registry); re-exported here
// for the existing importers.
export { MCX_COMMODITIES, MCX_ALL_ROOTS, MCX_AGRI_COMMODITIES, CDS_CURRENCIES };

// Kite spot-index quote-keys → tradeable F&O underlying root. The chart
// + order modals use the same translation so e.g. "NIFTY 50" → "NIFTY"
// → NIFTY*FUT instead of trying to place an index spot order / fetch a
// chart by the non-tradeable spot key.
export const KITE_INDEX_QUOTE_KEY_TO_ROOT = {
  'NIFTY 50':           'NIFTY',
  'NIFTY BANK':         'BANKNIFTY',
  'NIFTY FIN SERVICE':  'FINNIFTY',
  'NIFTY MID SELECT':   'MIDCPNIFTY',
  'NIFTY NEXT 50':      'NIFTYNXT50',
  'SENSEX':             'SENSEX',
  'BANKEX':             'BANKEX',
};

/**
 * Translate any anchor (Kite spot-index quote-key, MCX commodity root,
 * CDS currency root, or already-tradeable tradingsymbol) into the
 * nearest-month tradeable contract. Returns the original string when
 * the anchor doesn't need translation (e.g. RELIANCE, NIFTY26JUNFUT).
 *
 *   "NIFTY 50"      → "NIFTY26JUNFUT"
 *   "CRUDEOIL"      → "CRUDEOILM26JUNFUT"
 *   "GOLD"          → "GOLD26JUNFUT"
 *   "USDINR"        → "USDINR26JUNFUT"
 *   "RELIANCE"      → "RELIANCE"
 *   "NIFTY26JUNFUT" → "NIFTY26JUNFUT"
 *
 * Returns null when the instruments cache is cold AND the anchor needs
 * translation — caller falls back to the anchor itself.
 *
 * @param {string} anchor
 * @param {((root:string) => any) | null | undefined} findNearestFut
 * @returns {string | null}
 */
export function resolveAnchorToTradeable(anchor, findNearestFut) {
  const upper = String(anchor || '').toUpperCase();
  if (!upper) return null;
  // _NEXT virtual roots (e.g. CRUDEOIL_NEXT, USDINR_NEXT) need the bare
  // root for set lookups. Strip the suffix before checking MCX/CDS sets.
  const isNext   = upper.endsWith('_NEXT');
  const stripped = isNext ? upper.slice(0, -5) : upper;
  // Quote-key path (e.g. "NIFTY 50" → root "NIFTY"). Index quote-keys
  // never carry _NEXT, so use `upper` directly here.
  const indexRoot   = KITE_INDEX_QUOTE_KEY_TO_ROOT[upper];
  // Already-a-root path (e.g. "NIFTY", "BANKNIFTY") — when the
  // operator's setting carries the bare root the dict lookup misses,
  // so we ALSO match against INDEX_LTP_KEY whose keys ARE the roots.
  // Without this, default_symbol="NIFTY" returned "NIFTY" unchanged
  // and the modal opened on a non-tradeable underlying name.
  const isIndexRoot = !!INDEX_LTP_KEY[stripped];
  const isMcx       = MCX_ALL_ROOTS.has(stripped);
  const isCds       = CDS_CURRENCIES.has(stripped);
  const root        = indexRoot
                   || (isIndexRoot ? stripped : null)
                   || (isMcx || isCds ? stripped : null);
  if (!root) return upper;  // already tradeable (equity or specific contract)
  const fut = findNearestFut?.(root);
  return fut?.s ? String(fut.s) : null;
}

/**
 * Shared builder for the `{ root, quoteKey }` list handed to
 * `loadUnderlyingSpots` / `loadUnderlyingQuotes` — one implementation for
 * PositionStrip (NavStrip Exp P&L) and the derivatives page so the two can
 * never disagree on which contracts get subscribed.
 *
 *  - every distinct `root` resolves via `resolveUnderlying` (deduped by root);
 *  - every `anchors` entry (the REAL settlement-cycle future, e.g. GOLD's Feb
 *    future for a Dec option) is added once as `<ANCHOR>__ANCHOR`, keyed on
 *    the anchor's OWN best exchange, unless a pair already targets it.
 *
 * @param {object} a
 * @param {Iterable<string>} a.roots
 * @param {Iterable<{ anchor: string, fallbackExchange?: string }>} [a.anchors]
 * @param {((u:string) => any) | null | undefined} a.findNearestFuture
 * @param {(sym:string) => string[]} a.listExchangesForSymbol
 * @returns {Array<{ root: string, quoteKey: string }>}
 */
export function buildUnderlyingSpotPairs({ roots, anchors = [], findNearestFuture, listExchangesForSymbol }) {
  /** @type {Array<{ root: string, quoteKey: string }>} */
  const out = [];
  const seenRoots = new Set();
  for (const root of roots || []) {
    if (!root || seenRoots.has(root)) continue;
    seenRoots.add(root);
    const r = resolveUnderlying(root, findNearestFuture);
    if (r?.quoteKey) out.push({ root, quoteKey: r.quoteKey });
  }
  for (const a of anchors || []) {
    const anchor = String(a?.anchor || '').toUpperCase();
    if (!anchor || out.some((p) => p.quoteKey.endsWith(`:${anchor}`))) continue;
    out.push({
      root: `${anchor}__ANCHOR`,
      quoteKey: anchorQuoteKey(anchor, listExchangesForSymbol(anchor), a?.fallbackExchange || 'MCX'),
    });
  }
  return out;
}

/**
 * Contract representing `root`, the one rule for grids and payoff:
 * index / equity -> spot symbol; commodity / currency -> the held anchor (of
 * `expiryIso` when given), else the future settling that expiry, else
 * front-month. Null when the expiry has no listed future.
 */
function _underlyingContract(/** @type {string} */ r, /** @type {string|null|undefined} */ expiryIso, /** @type {any} */ d) {
  const isMcx = MCX_ALL_ROOTS.has(r);
  if (isMcx || CDS_CURRENCIES.has(r)) {
    const rows = expiryIso ? filterHeldRowsByExpiryIso(d.rows, d.getInst, expiryIso) : d.rows;
    const held = pickHeldAnchorContract(r, rows, d.decomposeSymbol);
    if (held) return held;
    if (expiryIso) {
      const futs = d.listFutures?.(r) ?? [];
      const need = isMcx
        ? mcxUnderlyingFutureForExpiry(r, expiryIso, d.listFutures)
        : (futs.find((/** @type {any} */ f) => f.x >= expiryIso)?.s ?? null);
      if (need) return String(need).toUpperCase();
      if (futs.length) return null;
    }
  }
  return resolveUnderlyingTradingsymbol(r, d.findNearestFuture);
}

/**
 * Pure core of `underlyingQuote` (underlyingSpotStore.svelte.js).
 *
 * ltp: the contract's tick, else its batch quote, else the held row's
 * `underlying_ltp`. prevClose: the book-sourced settlement of that contract;
 * the quote close only when there is none, tagged `basis: 'quote'`. Both must
 * belong to the current session. chgPct is computed from the returned pair.
 *
 * @param {string} root
 * @param {{ expiryIso?: string|null }} opts
 * @param {any} d - { rows, quotes, getSnap, findNearestFuture, listFutures, getInst, decomposeSymbol, now? }
 * @returns {{ contract: string|null, ltp: number|null, prevClose: number|null,
 *   chgPct: number|null, basis: 'settlement'|'quote'|null, asOf: number|null }}
 */
export function buildUnderlyingQuote(root, opts, d) {
  const r = String(root || '').toUpperCase();
  const contract = r ? _underlyingContract(r, opts?.expiryIso, d) : null;
  if (!contract) return { contract: null, ltp: null, prevClose: null, chgPct: null, basis: null, asOf: null };
  const now = d.now ?? Date.now();
  const boundary = sessionBoundaryMs(now);
  const front = resolveUnderlyingTradingsymbol(r, d.findNearestFuture);
  const snap = d.getSnap(contract);
  // Batch-cache entry fetched for THIS contract.
  const cached = [d.quotes?.[`${contract}__ANCHOR`], d.quotes?.[r]].find((q, i) =>
    q && (q.quote_key ? q.quote_key.endsWith(`:${contract}`) : (i === 0 || contract === front)));

  let ltp = /** @type {number|null} */ (null);
  let asOf = /** @type {number|null} */ (null);
  const take = (/** @type {any} */ v, /** @type {any} */ at) => {
    if (ltp == null && Number(v) > 0) { ltp = Number(v); asOf = Number(at) > 0 ? Number(at) : null; }
  };
  take(snap?.ltp, snap?.ltp_written_at);
  // The root alias ticks with the front-month contract.
  if (contract === front && r !== contract) take(d.getSnap(r)?.ltp, d.getSnap(r)?.ltp_written_at);
  if (cached && !(Number(cached.ltp_at) > 0 && now - cached.ltp_at > STALE_READ_MAX_MS)) take(cached.ltp, cached.ltp_at);
  take((d.rows || []).find((/** @type {any} */ row) =>
    String(row?.underlying_anchor_contract || '').toUpperCase() === contract && Number(row?.underlying_ltp) > 0)?.underlying_ltp, null);

  let prevClose = null;
  /** @type {'settlement'|'quote'|null} */
  let basis = null;
  if (Number(snap?.close) > 0 && Number(snap?.close_ts) >= boundary) {
    prevClose = Number(snap.close);
    basis = closeSourcePriority(snap.close_source) === closeSourcePriority('position') ? 'settlement' : 'quote';
  } else if (Number(cached?.prev_close) > 0 && Number(cached?.close_at) >= boundary) {
    prevClose = Number(cached.prev_close);
    basis = 'quote';
  }
  const px = /** @type {number|null} */ (ltp);
  const chgPct = px != null && prevClose != null ? ((px - prevClose) / prevClose) * 100 : null;
  return { contract, ltp, prevClose, chgPct, basis, asOf };
}
