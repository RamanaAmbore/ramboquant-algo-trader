// Pulse row -> order-ticket openers, extracted verbatim from MarketPulse.svelte
// (no behaviour change). Every reactive dependency (instrument lookup, the
// instruments-ready promise, realAccounts, findNearestFuture) is read through a
// getter AT CALL TIME, so the late-bound `$state` values the component assigns
// in onMount are always current. realAccounts is written through a setter.
import { resolveVirtual, isVirtualRootShape } from '$lib/data/rootOf.js';
import { symbolRoot } from '$lib/data/decomposeSymbol.js';
import { isRealAcct } from '$lib/data/accountSort.js';
import { resolveCloseSeed } from '$lib/order/lotQty.js';
import { lotSizeFrom } from '$lib/data/lotSize.js';
import { portfolioStore } from '$lib/data/portfolioStore.svelte.js';

/**
 * @param {{
 *   getInstrument: () => ((s: string) => any) | null,
 *   getFindNearestFuture: () => ((u: string) => any) | null,
 *   getInstrumentsReady: () => Promise<unknown>,
 *   getRealAccounts: () => string[],
 *   setRealAccounts: (a: string[]) => void,
 *   fetchAccounts: () => Promise<any>,
 *   openTicket: (p: any) => void,
 * }} deps
 */
export function createPulseTicketActions({
  getInstrument, getFindNearestFuture, getInstrumentsReady,
  getRealAccounts, setRealAccounts, fetchAccounts, openTicket,
}) {
  // Derive BUY/SELL side from the position's signed qty.
  function _computeTicketSide(/** @type {any} */ r) {
    if (r.src?.p && r.qty_pos > 0) return 'SELL';
    return 'BUY';
  }

  /** Resolve a row's `tradingsymbol` through the virtual-root map
   *  before it's used for `getInstrument`/`openTicket`. Most virtual-
   *  root MCX rows already carry the real resolved contract in
   *  `r.tradingsymbol` (resolved upstream), so this is a no-op for
   *  them. It matters for a row whose OWN `tradingsymbol` is still the
   *  bare virtual-root string (e.g. a watchlist item added via the
   *  symbol picker's virtual-root suggestion, or a stub anchor row) —
   *  unresolved, `getInstrument` misses (lot/qty come back 0) and
   *  Submit would send the literal root string ("GOLD") to the broker.
   *
   *  Awaits `_instrumentsReady` FIRST — `resolveVirtual()` reads the
   *  rootOf.js front/back-month map, which is only seeded once the
   *  instruments cache is warm. Resolving before that await would read
   *  a cold map on a click that lands right after page load and wrongly
   *  report `ok: false` for a root that's actually resolvable once the
   *  cache catches up a moment later.
   *
   *  `ok: false` only on a genuine cold-cache/unresolvable miss — same
   *  "bare alpha root on an MCX/CDS row, unresolved by `resolveVirtual`"
   *  shape `isVirtualRootShape()` (rootOf.js) tests, also used by the
   *  derivatives Legs-anchor-row click guard
   *  (`+page.svelte:_anchorIsTradable`) — callers must skip opening the
   *  ticket rather than open it with a broken symbol. */
  async function _resolveRowTicketSymbol(/** @type {any} */ r) {
    await getInstrumentsReady();
    const rawSym = String(r?.tradingsymbol || '').toUpperCase();
    const exch = String(r?.exchange || '').toUpperCase();
    const resolved = String(resolveVirtual(rawSym, exch) || '').toUpperCase();
    const isUnresolvedVirtualRoot = isVirtualRootShape(rawSym, exch) && resolved === rawSym;
    return { symbol: resolved, ok: !isUnresolvedVirtualRoot };
  }

  // Lazy-resolve realAccounts if onMount hasn't finished yet.
  async function _ensureRealAccountsLoaded() {
    if (getRealAccounts().length) return;
    try {
      const r2 = await fetchAccounts();
      setRealAccounts((r2?.accounts || [])
        .map(/** @param {any} a */ (a) => String(a?.account_id || ''))
        .filter(Boolean));
    } catch (_) { /* leave empty — ticket's self-fetch backstop will fill */ }
  }

  // Build and open the order ticket from a unified row object.
  // Use the row's own account field directly — each position/holding
  // row carries one unmasked account id for admin sessions.
  async function _openTicketFromRow(/** @type {any} */ r) {
    // Resolve a bare virtual-root tradingsymbol (see
    // `_resolveRowTicketSymbol`'s own doc, including its own
    // `_instrumentsReady` await) BEFORE it's used for lot-size lookup or
    // the ticket itself — a genuinely unresolvable root (cold cache)
    // skips opening the ticket rather than submitting a broken symbol.
    // D2 fix (2026-09): the instruments-cache wait matters here too — a
    // click that lands before the cache has loaded (first click after
    // page load / a fresh trading day) used to fall back to a bogus
    // lot=1, and OrderTicket then sent the raw contract count as if it
    // were lots, a ~75x oversize CLOSE order. `_resolveRowTicketSymbol`
    // already awaited the SAME cache, so by here it's warm.
    const { symbol: _tsym, ok: _tsymOk } = await _resolveRowTicketSymbol(r);
    if (!_tsymOk) return;
    const inst = getInstrument()?.(_tsym);
    const lot = lotSizeFrom(inst, r);
    const side = _computeTicketSide(r);
    const preAccount = isRealAcct(r.account) ? String(r.account) : '';
    await _ensureRealAccountsLoaded();
    // Pass currentQty (signed position qty) so SymbolPanel's footer
    // Submit button reflects the real pending action ("Submit · CLOSE ·
    // SELL 75") for position rows. Watchlist/mover/anchor rows (no
    // position) get currentQty=0.
    const rowPosQty = r.src?.p ? (Number(r.qty_pos) || 0) : 0;
    // A Pulse row is per (account, symbol) but MERGES product legs (NRML+MIS),
    // so `qty_pos` can be a multi-product sum. Seed the close from exactly one
    // account+product leg of the live book, never the merged total.
    const _seed = rowPosQty !== 0 && preAccount
      ? resolveCloseSeed({ symbol: _tsym, account: preAccount, product: r.product,
          signedQty: rowPosQty, positionRows: portfolioStore.positions.rows })
      : null;
    const posQty = _seed ? _seed.currentQty : rowPosQty;
    openTicket({
      symbol:     _tsym,
      exchange:   r.exchange,
      side:       posQty > 0 ? 'SELL' : (posQty < 0 ? 'BUY' : side),
      qty:        Math.abs(posQty) || lot,
      lotSize:    lot,
      accounts:   getRealAccounts(),
      account:    preAccount,
      currentQty: posQty,
      action:     posQty !== 0 ? 'close' : 'open',
      // 2026-11 real-money audit fix — pass the row's own REAL product
      // (MIS/NRML/CNC) so a "Close" click prepares a close in the SAME
      // product the position is actually held in. `r.product` is only
      // set when every leg merged into this row agreed on one product
      // (see mergePositionRows); `undefined` here lets OrderTicket fall
      // back to its own default (NRML for F&O / CNC for equity) exactly
      // as before this fix, rather than guessing a possibly-wrong one.
      product:    posQty !== 0 ? (r.product || _seed?.product || undefined) : undefined,
    });
  }

  // "Place order" context-menu item (2026-10-22 unification) — a
  // GENERIC, always-BUY-default ticket, distinct from `_openTicketFromRow`
  // above (which is reverse-side/close-biased whenever a position
  // exists — the same ticket a plain row click has always opened). The
  // menu needs both: "Place order" for adding a fresh leg regardless of
  // any existing position's direction, and "Close (sell/buy)" (wired to
  // `_openTicketFromRow`) for flattening it. For watchlist/mover rows
  // with no position, the two are functionally identical (both open a
  // fresh BUY/open ticket) — Close simply never renders there since
  // currentQty is 0.
  async function _openTicketGeneric(/** @type {any} */ r) {
    // Same bare virtual-root resolve/guard as `_openTicketFromRow` — see
    // `_resolveRowTicketSymbol`'s own doc (it awaits the instruments
    // cache itself).
    const { symbol: _tsym, ok: _tsymOk } = await _resolveRowTicketSymbol(r);
    if (!_tsymOk) return;
    const inst = getInstrument()?.(_tsym);
    const lot = lotSizeFrom(inst, r);
    const preAccount = isRealAcct(r.account) ? String(r.account) : '';
    await _ensureRealAccountsLoaded();
    const posQty = r.src?.p ? (Number(r.qty_pos) || 0) : 0;
    openTicket({
      symbol:     _tsym,
      exchange:   r.exchange,
      side:       'BUY',
      qty:        lot, // 0 = unknown; the ticket blocks F&O until resolved (issue 187)
      lotSize:    lot,
      accounts:   getRealAccounts(),
      account:    preAccount,
      currentQty: posQty,
      action:     'open',
    });
  }

  // "Promote a draft to a real order" (2026-10; qty/account carried
  // over 2026-11-04) — clicking a draft row (anywhere except the
  // .draft-select-cb checkbox, intercepted earlier in
  // _tryHandleRowButton) opens the SAME pre-filled ticket the
  // derivatives page's own executeDraft() opens: qty from the draft's
  // own recorded size (operator can still adjust it in the ticket),
  // side from the sign of the draft's qty, price from the draft's
  // avg_cost, action:'open' (a draft is always a hypothetical NEW
  // position, never a close).
  // `_draftId` threads through so the SymbolPanel onSubmit handler below
  // can clean up the originating payoffDrafts entry on a real PAPER/LIVE
  // fill — nothing here auto-submits; the operator still reviews/edits
  // in the ticket and presses Submit themselves.
  async function _openTicketFromDraftRow(/** @type {any} */ r) {
    await getInstrumentsReady();
    const sym  = String(r.tradingsymbol || '').toUpperCase();
    const inst = getInstrument()?.(sym);
    const lot  = lotSizeFrom(inst, r);
    const side = Number(r.qty_pos) < 0 ? 'SELL' : 'BUY';
    const preAccount = isRealAcct(r.account) ? String(r.account) : '';
    await _ensureRealAccountsLoaded();
    const avg = Number(r.avg_combined);
    // Exchange resolution (2026-10-23 fix, live incident: a hardcoded
    // 'NFO' default here reached OrderTicket as a misleading hint on an
    // instruments-cache miss — an MCX GOLD option showed the generic
    // "Market closed" warning while MCX was genuinely open). OrderTicket
    // itself now does the SAME root-based rescue as a last resort before
    // trusting this hint, but resolve it here too so the hint is never
    // actively wrong when the cache IS warm for the contract's root
    // future even though the option row itself missed.
    const _draftRoot = symbolRoot(sym);
    const _draftRootFut = _draftRoot && getFindNearestFuture() ? getFindNearestFuture()(_draftRoot) : null;
    openTicket({
      symbol:    sym,
      exchange:  r.exchange || inst?.e || _draftRootFut?.e || '',
      side,
      action:    'open',
      // 2026-11-04 fix (operator: "basically the draft position
      // details to be used to place the order in the same direction")
      // — carries over the draft's own unsigned contract qty (same
      // units OrderTicket's `qty` prop expects — raw contracts, not
      // lots; `r.qty_pos` is payoffDrafts' signed contracts via
      // draftEntryToPositionRow). Falls back to one lot only when the
      // draft's own qty is missing/zero. Mirrors the equivalent fix in
      // derivatives/+page.svelte's executeDraft().
      qty:       Math.abs(Number(r.qty_pos) || 0) || lot,
      lotSize:   lot,
      price:     Number.isFinite(avg) && avg > 0 ? avg : undefined,
      accounts:  getRealAccounts(),
      account:   preAccount,
      _draftId:  r.draftId,
      // Draft → real promotion (2026-10, addendum 4): only Ticket/Chart
      // may be active — Chain and CLI don't apply to a single-leg
      // what-if promotion. SymbolPanel falls back to allowedTabs[0]
      // ('ticket') for any unresolved default, which is exactly what
      // this flow wants. Mirrors the derivatives page's own
      // executeDraft() — both entry points must behave identically.
      allowedTabs: ['ticket', 'chart'],
    });
  }

  return { _computeTicketSide, _resolveRowTicketSymbol, _ensureRealAccountsLoaded,
           _openTicketFromRow, _openTicketGeneric, _openTicketFromDraftRow };
}
