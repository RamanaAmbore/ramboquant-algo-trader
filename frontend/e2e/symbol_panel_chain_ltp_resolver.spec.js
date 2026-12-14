/**
 * symbol_panel_chain_ltp_resolver.spec.js
 *
 * Regression guard for the Chain-tab header price chip's LTP resolution in
 * `SymbolPanel.svelte` — a structural source-check (no jsdom/testing-library
 * wired into Vitest for this codebase, and a live-DOM assertion would need
 * a real tick under a specific contract to be present — flaky outside live
 * market hours).
 *
 * History:
 *
 * - 2026-10-17: `_ltpSym` used to be the BARE root (`_parseRoot(_localSymbol)`,
 *   e.g. "NIFTY") fed directly into `liveSnap()`. That's not itself a
 *   live-ticked quote key for an index underlying (Kite ticks it under
 *   "NIFTY 50") or a cold/unheld MCX commodity (no virtual-root alias
 *   published yet) — `liveSnap(bareRoot)` silently resolved to null,
 *   erasing the `.oes-tab-ltp` field the whole time Chain was active. Fixed
 *   by resolving the root through `resolveUnderlyingTradingsymbol()` before
 *   calling `liveSnap()`, falling back to the bare root.
 *
 * - 2026-12-14 (Fix A, live incident: "chain strike prices flicker to a
 *   stale value for GOLD/GOLDM") — `resolveUnderlyingTradingsymbol()` alone
 *   is a plain front-month lookup, which for a MCX bimonthly-cycle
 *   commodity (GOLD/GOLDM/SILVER/SILVERM, whose real futures trade on a
 *   WIDER cycle than their options) can resolve a DIFFERENT contract than
 *   the backend's own real anchor/devolvement future — the chip then flips
 *   between two genuinely different real prices (~₹2,100 apart on GOLD),
 *   which looks exactly like "flickers to stale". `_ltpSym`/`_ltp` are now
 *   thin wrappers around a single `_chainChip` derived that calls
 *   `resolveChainHeaderChip()` (`$lib/data/resolveUnderlying.js`) — the
 *   SAME shared anchor-resolution chain the Payoff chart / Legs-grid
 *   underlying-anchor row / NavStrip / Pulse already use. A HELD position's
 *   real `underlying_anchor_contract` overrides the naive front-month
 *   guess; an unheld/browsing-only underlying keeps the exact prior
 *   front-month fallback. `resolveChainHeaderChip()`'s own behaviour
 *   (including the cache-version-dependent `findNearestFuture` resolution
 *   and the bare-root fallback) is unit-tested directly in
 *   `resolveUnderlying.test.js` — this spec only guards that SymbolPanel
 *   wires it in correctly (imports it, feeds it live rows + a live-tick
 *   getter, reads $instrumentsCacheVersion for D2-class cache reactivity,
 *   and keeps the non-chain-tab branch unaffected).
 *
 * Run:
 *   npx playwright test e2e/symbol_panel_chain_ltp_resolver.spec.js \
 *   --project=chromium-desktop
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';

const SRC = readFileSync(
  new URL('../src/lib/SymbolPanel.svelte', import.meta.url),
  'utf-8'
);

function sliceDerivedBlock(/** @type {string} */ name) {
  const re = new RegExp(`const ${name} = \\$derived(?:\\.by)?\\(`);
  const m = SRC.match(re);
  expect(m, `could not locate "const ${name} = $derived..." in SymbolPanel.svelte`).toBeTruthy();
  const start = m.index;
  let depth = 0;
  let i = start;
  let seenOpen = false;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '(') { depth++; seenOpen = true; }
    else if (SRC[i] === ')') {
      depth--;
      if (seenOpen && depth === 0) { i++; break; }
    }
  }
  return SRC.slice(start, i);
}

test.describe('SymbolPanel Chain-tab LTP resolution (2026-10-17 fix; re-based onto the shared anchor resolver 2026-12-14)', () => {
  test('imports resolveChainHeaderChip + decomposeSymbol + findNearestFuture + instrumentsCacheVersion', () => {
    expect(SRC).toMatch(/import\s*\{[^}]*\bresolveChainHeaderChip\b[^}]*\}\s*from\s*['"]\$lib\/data\/resolveUnderlying\.js['"]/);
    expect(SRC).toMatch(/import\s*\{\s*decomposeSymbol\s*\}\s*from\s*['"]\$lib\/data\/decomposeSymbol\.js['"]/);
    expect(SRC).toMatch(/import\s*\{\s*findNearestFuture,\s*instrumentsCacheVersion,/);
  });

  test('_chainChip resolves through resolveChainHeaderChip, fed combined positions+holdings rows and decomposeSymbol', () => {
    const block = sliceDerivedBlock('_chainChip');
    expect(block).toMatch(/resolveChainHeaderChip\(\s*root,\s*rows,\s*decomposeSymbol,\s*findNearestFuture,/);
    expect(block).toMatch(/portfolioStore\.positions\.rows/);
    expect(block).toMatch(/portfolioStore\.holdings\.rows/);
  });

  test('_chainChip depends on $instrumentsCacheVersion (D2-class cache-reactivity guard)', () => {
    const block = sliceDerivedBlock('_chainChip');
    expect(block).toMatch(/\$instrumentsCacheVersion/);
  });

  test('_chainChip is only consulted for the Chain tab — ticket/chart tabs keep the plain liveSnap(_localSymbol) lookup', () => {
    const block = sliceDerivedBlock('_chainChip');
    expect(block).toMatch(/_activeTab\s*!==\s*'chain'/);

    const ltpSymBlock = sliceDerivedBlock('_ltpSym');
    expect(ltpSymBlock).toMatch(/_activeTab\s*===\s*'chain'\s*\?\s*_chainChip\.ltpSym\s*:\s*_localSymbol/);

    const idx = SRC.indexOf('const _ltp = $derived(');
    expect(idx).toBeGreaterThan(-1);
    let depth = 0, i = idx + 'const _ltp = $derived('.length - 1, seenOpen = false;
    for (; i < SRC.length; i++) {
      if (SRC[i] === '(') { depth++; seenOpen = true; }
      else if (SRC[i] === ')') { depth--; if (seenOpen && depth === 0) { i++; break; } }
    }
    const ltpBlock = SRC.slice(idx, i);
    expect(ltpBlock).toMatch(/_activeTab\s*===\s*'chain'\s*\?\s*_chainChip\.ltp\s*:\s*\(liveSnap\(_ltpSym\)\?\.ltp/);
  });

  test('bare-root fallback is preserved for the degenerate empty-root case (today\'s working MCX virtual-root-alias case must not regress)', () => {
    const block = sliceDerivedBlock('_chainChip');
    expect(block).toMatch(/if \(!root\) return \{ ltpSym: _localSymbol, ltp: liveSnap\(_localSymbol\)\?\.ltp \?\? null \};/);
  });
});
