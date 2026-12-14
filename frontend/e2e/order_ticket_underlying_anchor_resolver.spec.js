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
 * 4. (Same-day follow-up audit) `_underlyingChange` read
 *    `liveSnap(_chainChip.ltpSym)?.day_change_pct` — a DIFFERENT symbol key
 *    than the one `_underlyingLtp` (`_chainChip.ltp`) actually resolved
 *    from. The backend publishes ticks under BOTH the front-month
 *    contract and the root alias; `close`/`day_change_pct` may be
 *    populated only on the key the tick actually arrived under. Net
 *    effect: an unheld MCX futures ticket whose LTP resolved via the
 *    bare-root fallback could show Chg% "—" even though a real value
 *    existed under that same root key. Fixed: `resolveChainHeaderChip()`
 *    now also returns `resolvedSym` — the key `ltp` actually came from —
 *    and `_underlyingChange` reads `day_change_pct` off THAT key, never
 *    the merely-intended `ltpSym`. See `resolveUnderlying.js`'s own
 *    docstring and `resolveUnderlying.test.js`'s "resolvedSym/ltp
 *    consistency" suite for the pure-function regression coverage.
 *
 * 5. (Confirmed defect from the same audit) Fix #1 above made `_rootSym`
 *    resolve a header for the FIRST time on any MCX/CDS option ticket —
 *    including an UNHELD GOLD/GOLDM/SILVER/SILVERM option, the four MCX
 *    roots whose real futures trade on a wider-than-monthly cycle than
 *    their options. With no held position to anchor against
 *    (`pickHeldAnchorContract` resolves nothing), the only fallback left
 *    is the front-month future — CONFIRMED WRONG for these four roots
 *    specifically (~₹2,100 off on GOLD). Before rendering nothing was
 *    better than confidently rendering a wrong contract's price. Fixed:
 *    `_chainChip` now suppresses the header entirely (returns
 *    `{ ltpSym: null, ltp: null, resolvedSym: null }`) for exactly this
 *    case — exchange MCX, root in `MCX_WIDE_CYCLE_ROOTS`, ticket symbol
 *    is an option (`decomposeSymbol(sym)?.kind === 'opt'`), and
 *    `pickHeldAnchorContract` resolves nothing — restoring the
 *    PRE-Fix-#1 behaviour (no header) for that one case only. The gate
 *    does NOT also check `exch === 'MCX'` — GOLD/GOLDM/SILVER/SILVERM
 *    options exist ONLY on MCX, so root-in-set + option-kind already
 *    implies MCX structurally; adding an `exch` check would only ever
 *    introduce a false-negative window (`_exchange` defaults to 'NSE',
 *    and `_resolvedExchange` can sit at that stale default for one
 *    render during a cold instruments-cache mount) that lets the
 *    confirmed-wrong price through anyway. An unheld
 *    FUTURE ticket on these roots (already correct pre-fix, via the
 *    seeded virtual-root slot), every other MCX/CDS commodity's
 *    front-month fallback (genuinely same-month, correct), and a HELD
 *    GOLD/GOLDM/SILVER/SILVERM position's real anchor (Fix #2/#3, still
 *    resolved via `pickHeldAnchorContract` first) are all unaffected.
 *    No exported constant for this exact 4-root set exists anywhere in
 *    the codebase (confirmed by grep — the backend's old hardcoded
 *    `_MCX_VERIFIED_MONTHLY_FUTURES` name-list was removed 2026-11-28,
 *    and both the backend and `resolveUnderlying.js` now derive this
 *    purely from live instrument data); `MCX_WIDE_CYCLE_ROOTS` mirrors
 *    the set documented identically in `resolveUnderlying.js` (lines
 *    ~389-390) and the backend's `resolve_mcx_option_underlying_future()`
 *    docstring (derivatives.py) rather than reusing a constant that does
 *    not exist.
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
    // Regex allows additional named imports from resolveUnderlying.js on
    // the same line (e.g. `pickHeldAnchorContract`, added by a sibling
    // GOLD/GOLDM wide-cycle fix) — this test only needs to confirm the
    // two it names are present, not that the import line is byte-exact.
    expect(SRC).toMatch(/import\s*\{\s*resolveChainHeaderChip,\s*filterHeldRowsByContractMonth[^}]*\}\s*from\s*['"]\$lib\/data\/resolveUnderlying\.js['"]/);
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

    // 2026-12-14 follow-up fix — _underlyingChange must read day_change_pct
    // off `_chainChip.resolvedSym` (the SAME key `_underlyingLtp` itself
    // resolved from), never `_chainChip.ltpSym` (the resolver's merely-
    // intended symbol, which can diverge from the key the live tick
    // actually arrived under — see resolveUnderlying.js's own docstring
    // and resolveUnderlying.test.js's "resolvedSym/ltp consistency"
    // regression suite).
    const chgBlock = sliceDerivedBlock('_underlyingChange');
    expect(chgBlock).toMatch(/_chainChip\.resolvedSym/);
    expect(chgBlock).toMatch(/day_change_pct/);
    // Must NOT have reverted to reading day_change_pct off the plain
    // ltpSym field.
    expect(chgBlock).not.toMatch(/liveSnap\(_chainChip\.ltpSym\)/);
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

  // 5. (Same-day follow-up audit, confirmed defect) Fix #1 above made
  // `_rootSym` resolve for the FIRST time on any MCX/CDS option ticket,
  // including GOLD/GOLDM/SILVER/SILVERM — the four MCX roots whose real
  // futures trade on a wider-than-monthly cycle than their options (see
  // `resolveChainHeaderChip`/`pickHeldAnchorContract`'s own docstrings in
  // resolveUnderlying.js and the backend's
  // `resolve_mcx_option_underlying_future()` docstring, derivatives.py).
  // An UNHELD ticket on one of these four roots has no held-position
  // anchor to resolve against (`pickHeldAnchorContract` returns null), so
  // the only fallback `resolveChainHeaderChip` has left is the front-month
  // future — CONFIRMED WRONG for these four roots specifically (~₹2,100
  // off on GOLD). `_chainChip` now suppresses the header entirely for
  // exactly this case (unheld + MCX + option + root in the wide-cycle
  // set), restoring the PRE-Fix-#1 behaviour (no header, not wrong data)
  // for that one case only. No exported constant for this exact 4-root
  // set exists anywhere in the codebase to reuse (confirmed by grep) —
  // both the backend and `resolveUnderlying.js` deliberately derive it
  // purely from live instrument data; `MCX_WIDE_CYCLE_ROOTS` mirrors the
  // documented set rather than reusing a constant that does not exist.
  //
  // The real BEHAVIORAL coverage (unheld GOLD suppressed, unheld NFO/
  // unheld CRUDEOIL controls still render, held GOLD still resolves its
  // real anchor) lives in `orderTicketChainChipMcxWideCycleSuppression.
  // test.js` (Vitest) — this file extracts and EXECUTES the real
  // `_chainChip` block with the real `resolveUnderlying.js` imports,
  // since Playwright here has no $lib alias resolution for a behavioral
  // check (see this file's own header comment re `_autoFillFromQuote`).
  // These are structural-only guards that the wiring exists and that the
  // suppression branch runs BEFORE the unconditional `resolveChainHeaderChip`
  // fallback call, not after.
  test('_chainChip defines MCX_WIDE_CYCLE_ROOTS as exactly GOLD/GOLDM/SILVER/SILVERM', () => {
    const idx = SRC.indexOf('const MCX_WIDE_CYCLE_ROOTS');
    expect(idx, 'could not locate MCX_WIDE_CYCLE_ROOTS constant').toBeGreaterThan(-1);
    const line = SRC.slice(idx, SRC.indexOf('\n', idx));
    expect(line).toMatch(/new Set\(\['GOLD', 'GOLDM', 'SILVER', 'SILVERM'\]\)/);
  });

  test('_chainChip suppresses the header for an unheld option on a wide-cycle root, before the unconditional resolveChainHeaderChip fallback', () => {
    const block = sliceDerivedBlock('_chainChip');
    // Gate exists and checks: root in the wide-cycle set, option kind,
    // and no held anchor resolved (pickHeldAnchorContract falsy).
    // Deliberately NOT `exch === 'MCX'` too — GOLD/GOLDM/SILVER/SILVERM
    // options exist only on MCX, so root+kind already implies MCX;
    // adding an exch check would only open a false-negative window
    // (`_exchange`/`_resolvedExchange` can sit at the stale 'NSE' default
    // during a cold instruments-cache mount).
    expect(block).toMatch(/MCX_WIDE_CYCLE_ROOTS\.has\(_rootSym\)/);
    expect(block).not.toMatch(/exch === 'MCX'/);
    expect(block).toMatch(/kind === 'opt'/);
    expect(block).toMatch(/!pickHeldAnchorContract\(_rootSym, rows, decomposeSymbol\)/);
    // The suppression branch returns BEFORE the unconditional
    // resolveChainHeaderChip() call — never after it (which would mean
    // the wrong-contract price was already computed/shown first).
    const gateIdx = block.indexOf('MCX_WIDE_CYCLE_ROOTS.has(_rootSym)');
    const fallbackIdx = block.indexOf('return resolveChainHeaderChip(');
    expect(gateIdx).toBeGreaterThan(-1);
    expect(fallbackIdx).toBeGreaterThan(-1);
    expect(gateIdx).toBeLessThan(fallbackIdx);
    // The suppressed return is the same shape as the pre-existing
    // !_rootSym early return — ltp: null (and ltpSym: null), which the
    // template's `{#if _rootSym && _underlyingLtp != null}` gate (A1
    // header) and the B6 moneyness guard (`!_underlyingLtp`) both already
    // treat as "nothing to show", not "header present but blank".
    const suppressReturnIdx = block.indexOf('{ ltpSym: null, ltp: null', gateIdx);
    expect(suppressReturnIdx).toBeGreaterThan(gateIdx);
    expect(suppressReturnIdx).toBeLessThan(fallbackIdx);
  });

  test('A1 header template gate suppresses rendering entirely (not a blank/placeholder header) when _underlyingLtp is null', () => {
    expect(SRC).toMatch(/\{#if _rootSym && _underlyingLtp != null\}/);
  });
});
