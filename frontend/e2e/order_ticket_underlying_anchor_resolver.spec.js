/**
 * order_ticket_underlying_anchor_resolver.spec.js
 *
 * Regression guard for OrderTicket.svelte's underlying-spot header chip
 * (`_underlyingLtp`/`_underlyingChange`, used by the A1 header display and
 * the B6 ATM/ITM/OTM moneyness calc) — a structural source-check (same
 * convention as `symbol_panel_chain_ltp_resolver.spec.js`: no jsdom/
 * testing-library wired into Vitest for this codebase, and a live-DOM
 * assertion would need a real tick under a specific contract to be
 * present — flaky outside live market hours).
 *
 * 2026-12-14 (frontend store-derivation audit, sibling of SymbolPanel's
 * Chain header chip Fix A) — two bugs found and fixed in OrderTicket.svelte:
 *
 * 1. `_underlyingSymbol()` only resolved a MCX/CDS root via `rootOf()`,
 *    which itself only resolves a FUTURES virtual root (its own comment:
 *    "options / equities pass through" unchanged). For any MCX/CDS OPTION
 *    (e.g. "GOLD26DEC125000CE") this returned null outright — `_rootSym`
 *    was always null, so the underlying-spot header never rendered for
 *    ANY MCX/CDS option ticket at all, regardless of the anchor-contract
 *    fix below. Fixed with a `decomposeSymbol()` fallback when `rootOf`
 *    doesn't resolve anything.
 *
 * 2. Once `_rootSym` resolves, the header/moneyness price used to come
 *    from `liveSnap(_rootSym)` alone — the backend's front-month
 *    virtual-root alias. For a HELD GOLD/GOLDM/SILVER/SILVERM position
 *    (bimonthly futures cycle — real futures trade on a WIDER cycle than
 *    their options) that is the WRONG contract. Fixed by reusing
 *    `resolveChainHeaderChip()` — the SAME shared resolver SymbolPanel's
 *    own Chain header chip calls — instead of re-deriving the "held
 *    anchor, else front-month, else bare root" tier chain a second time.
 *
 * 3. Caught in review: `pickHeldAnchorContract` (inside
 *    `resolveChainHeaderChip`) matches on ROOT only — correct for
 *    SymbolPanel's Chain chip (no single contract in view), but WRONG for
 *    a ticket open for one specific contract. Without scoping, a held
 *    CRUDEOIL Jul position's anchor could price a ticket for an unheld
 *    CRUDEOIL Jun option/future. Fixed with
 *    `filterHeldRowsByContractMonth()` — rows are pre-filtered to the
 *    ticket's OWN contract month before being handed to the resolver.
 *
 * `resolveChainHeaderChip()`/`filterHeldRowsByContractMonth()`'s own pure
 * logic is unit-tested directly in `resolveUnderlying.test.js` — this spec
 * only guards that OrderTicket wires them in correctly.
 *
 * Also guards the sibling `_autoFillFromQuote()` fix: the LIMIT-price
 * auto-fill now prefers the canonical, SSE-tick-driven `liveSnap(sym)?.ltp`
 * over the 2s REST depth-poll's own `ltp` field — BUT only when that store
 * value is BOTH a genuine WS-tick (`snap.ltp_ts > 0`) AND recent
 * (`!isTimestampStale(snap.ltp_ts, Date.now())`). A pre-merge audit caught a
 * broken first cut of this guard: `isTimestampStale` returns `false` ("not
 * stale") whenever `storedTs <= 0` — correct for its OWN caller
 * (`computeSymbolMerge`'s write-arbitration gate), but wrong reused here with
 * no `ltp_ts > 0` check, since every REST publisher in this codebase writes
 * `ltp_ts: 0` on purpose (positions/holdings/watchlist/pulse/movers polls,
 * plus the pre-open `ltp = prev_close` pin) — any such REST-origin value, or
 * a cold-hydrated-from-localStorage entry that never got a real SSE tick,
 * read as "fresh" under the unguarded check and could silently override this
 * ticket's own genuinely fresh depth-poll price. The `sym`/`liveSnap` read is
 * also wrapped in `untrack()` so the calling `$effect` (which only re-runs on
 * `_side`/`_type` changes, not on every live tick) doesn't pick up `sym`'s
 * reactive sources (`_resolvedSymbol`, a `$derived.by`) or `liveSnap`'s
 * `snapTick` dependency as new reactive triggers. The behavioral
 * REST-origin-vs-depth-poll case is covered in Vitest, not here —
 * `orderTicketAutoFillStaleness.test.js` (`new Function`-extracts and
 * executes the real `storeLtp` predicate with the real `isTimestampStale`
 * import; Playwright can't resolve `$lib/dateFormat.js`/`$lib/data/
 * symbolStoreArbitration.js` imports for a behavioral check without a
 * shadow copy).
 *
 * Run:
 *   npx playwright test e2e/order_ticket_underlying_anchor_resolver.spec.js \
 *   --project=chromium-desktop
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';

const SRC = readFileSync(
  new URL('../src/lib/order/OrderTicket.svelte', import.meta.url),
  'utf-8'
);

function sliceBlock(/** @type {string} */ startMarker) {
  const idx = SRC.indexOf(startMarker);
  expect(idx, `could not locate "${startMarker}" in OrderTicket.svelte`).toBeGreaterThan(-1);
  let depth = 0, i = idx + startMarker.length - 1, seenOpen = false;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '(') { depth++; seenOpen = true; }
    else if (SRC[i] === ')') { depth--; if (seenOpen && depth === 0) { i++; break; } }
  }
  return SRC.slice(idx, i);
}

function sliceDerivedBlock(/** @type {string} */ name) {
  // Multiple spaces allowed before `=` — this file aligns sibling const
  // declarations (e.g. `_underlyingLtp    = $derived(...)`).
  const re = new RegExp(`const ${name}\\s+= \\$derived(?:\\.by)?\\(`);
  const m = SRC.match(re);
  expect(m, `could not locate "const ${name} = $derived..." in OrderTicket.svelte`).toBeTruthy();
  return sliceBlock(m[0]);
}

test.describe('OrderTicket underlying-anchor resolver (2026-12-14 store-derivation audit fix)', () => {
  test('imports resolveChainHeaderChip + filterHeldRowsByContractMonth + decomposeSymbol + isTimestampStale', () => {
    expect(SRC).toMatch(/import\s*\{\s*resolveChainHeaderChip,\s*filterHeldRowsByContractMonth\s*\}\s*from\s*['"]\$lib\/data\/resolveUnderlying\.js['"]/);
    expect(SRC).toMatch(/import\s*\{\s*formatSymbol,\s*decomposeSymbol\s*\}\s*from\s*['"]\$lib\/data\/decomposeSymbol['"]/);
    expect(SRC).toMatch(/import\s*\{\s*isTimestampStale\s*\}\s*from\s*['"]\$lib\/data\/symbolStoreArbitration\.js['"]/);
  });

  test('_underlyingSymbol() falls back to decomposeSymbol when rootOf() does not resolve an MCX/CDS root (options/far-month futures)', () => {
    const fnIdx = SRC.indexOf('function _underlyingSymbol(');
    expect(fnIdx).toBeGreaterThan(-1);
    const body = SRC.slice(fnIdx, fnIdx + 900);
    // rootOf() still tried first (unchanged for the futures virtual-root case)
    expect(body).toMatch(/const r = rootOf\(up, ex\);/);
    // but when it doesn't resolve (r === up), fall through to decomposeSymbol
    // instead of returning null outright — this is the bug fix.
    expect(body).toMatch(/if \(r !== up\) return r;/);
    expect(body).toMatch(/const d = decomposeSymbol\(up\);/);
    expect(body).toMatch(/d\?\.root && d\.kind !== 'eq'/);
    // must NOT be the old "return r !== up ? r : null" one-liner that
    // discarded the decomposeSymbol fallback entirely.
    expect(body).not.toMatch(/return r !== up \? r : null;/);
  });

  test('_chainChip resolves through resolveChainHeaderChip, fed rows pre-filtered by filterHeldRowsByContractMonth', () => {
    const block = sliceDerivedBlock('_chainChip');
    expect(block).toMatch(/resolveChainHeaderChip\(\s*_rootSym,\s*rows,\s*decomposeSymbol,\s*findNearestFuture,/);
    expect(block).toMatch(/portfolioStore\.positions\.rows/);
    expect(block).toMatch(/portfolioStore\.holdings\.rows/);
    // Month-scoping fix — rows handed to the resolver are NOT the raw
    // combined positions+holdings list; they're pre-filtered to the
    // ticket's own contract month first.
    expect(block).toMatch(/const ticketMonth = decomposeSymbol\(sym\)\?\.month \?\? null;/);
    expect(block).toMatch(/const rows = filterHeldRowsByContractMonth\(allRows, decomposeSymbol, ticketMonth\);/);
  });

  test('_underlyingLtp/_underlyingChange derive from _chainChip, not a locally re-derived liveSnap(_rootSym)', () => {
    const ltpBlock = sliceDerivedBlock('_underlyingLtp');
    expect(ltpBlock).toMatch(/_chainChip\.ltp/);
    expect(ltpBlock).not.toMatch(/liveSnap\(_rootSym\)/);

    const chgBlock = sliceDerivedBlock('_underlyingChange');
    expect(chgBlock).toMatch(/_chainChip\.ltpSym/);
    expect(chgBlock).toMatch(/day_change_pct/);
  });

  test('B6 moneyness still reads _underlyingLtp (unchanged downstream contract)', () => {
    const block = sliceDerivedBlock('_moneyness');
    expect(block).toMatch(/_underlyingLtp/);
  });

  test('_autoFillFromQuote prefers the canonical liveSnap(sym)?.ltp over the depth-poll\'s own _lastQuote.ltp, gated on freshness', () => {
    const fnIdx = SRC.indexOf('function _autoFillFromQuote(');
    expect(fnIdx).toBeGreaterThan(-1);
    const fnEndIdx = SRC.indexOf('function onDepthQuote(', fnIdx);
    expect(fnEndIdx).toBeGreaterThan(-1);
    const body = SRC.slice(fnIdx, fnEndIdx);
    // Staleness gate — a cold-hydrated/abandoned OR REST-origin symbol's
    // carried-forward ltp must not beat the ticket's own guaranteed-fresh
    // 2s depth poll. `snap.ltp_ts > 0` is required IN ADDITION to the
    // non-stale check — see the module docstring for why the bare
    // `!isTimestampStale(...)` check alone (pre-merge-audit regression)
    // let a REST-origin value (ltp_ts: 0) through.
    expect(body).toMatch(/snap\?\.ltp && snap\.ltp_ts > 0 && !isTimestampStale\(snap\.ltp_ts, Date\.now\(\)\)\) \? snap\.ltp : null;/);
    // Pre-fix unguarded shape must be gone.
    expect(body).not.toMatch(/\(snap\?\.ltp && !isTimestampStale\(snap\.ltp_ts, Date\.now\(\)\)\) \? snap\.ltp : null;/);
    // storeLtp must be checked BEFORE _lastQuote.ltp in the pick chain.
    const storeIdx = body.indexOf('storeLtp && storeLtp > 0');
    const lastQuoteIdx = body.indexOf('_lastQuote.ltp && _lastQuote.ltp > 0');
    expect(storeIdx).toBeGreaterThan(-1);
    expect(lastQuoteIdx).toBeGreaterThan(-1);
    expect(storeIdx).toBeLessThan(lastQuoteIdx);
  });

  test('_autoFillFromQuote wraps the sym/liveSnap read in untrack() so the calling $effect only re-runs on _side/_type', () => {
    const fnIdx = SRC.indexOf('function _autoFillFromQuote(');
    const fnEndIdx = SRC.indexOf('function onDepthQuote(', fnIdx);
    const body = SRC.slice(fnIdx, fnEndIdx);
    expect(body).toMatch(/const storeLtp = untrack\(\(\) => \{/);
    const untrackIdx = body.indexOf('untrack(() => {');
    const closeIdx = body.indexOf('});', untrackIdx);
    // indexOf from untrackIdx, not 0 — the preceding doc-comment also
    // mentions `liveSnap(sym)` in prose, which must not satisfy this check.
    const liveSnapIdx = body.indexOf('liveSnap(sym)', untrackIdx);
    expect(untrackIdx).toBeGreaterThan(-1);
    expect(liveSnapIdx).toBeGreaterThan(untrackIdx);
    expect(liveSnapIdx).toBeLessThan(closeIdx);
  });
});
