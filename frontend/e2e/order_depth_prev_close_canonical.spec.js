/**
 * order_depth_prev_close_canonical.spec.js
 *
 * Regression guard for OrderDepth.svelte's "Prev" chip (2026-12-14
 * store-derivation audit fix) — a structural source-check (same
 * convention as `symbol_panel_chain_ltp_resolver.spec.js`: no jsdom/
 * testing-library wired into Vitest for this codebase).
 *
 * Bug: the "Prev" chip above the bid/ask depth ladder read
 * `q.ohlc.close` directly off this component's own 2s REST quote poll.
 * Per docs/reference/nav-pnl.md's "Kite close_price stale overnight" invariant, Kite's
 * `ohlc.close` is BHAV-copy-sourced and can lag the real prior-session
 * settlement by up to a full trading day — it must never be used as a
 * prev-close/day-change reference anywhere in this app. `symbolStore`'s
 * own `close` field is the canonical, priority-arbitrated prev-close
 * value (CLAUDE.md "Single arbitrated value per field — close is
 * priority-ordered") that every other surface in the app already reads
 * instead of a raw per-poll quote field.
 *
 * Fix: prefer `liveSnap(symbol)?.close`; fall back to this poll's own
 * `q.ohlc.close` only when symbolStore has no entry yet for this exact
 * symbol (a just-picked Chain strike with no position/watchlist/pulse
 * row) — the same "never blank, fall back to a raw quote" convention the
 * rest of the app already applies (e.g. `buildUndLiveFallbackEntry`).
 *
 * 2026-12-14 follow-up (same audit pass): the first cut above had no
 * freshness check on the store's own `close` — a symbol an operator
 * hasn't actively viewed in a while can carry a `close` restored from
 * localStorage that is one or more full trading SESSIONS old, which
 * would then silently beat a genuinely fresh `ohlc.close` from the
 * CURRENT session's live quote. Fixed: gate the store's `close` on
 * `close_ts >= sessionBoundaryMs()` (the same session-boundary
 * convention `symbolStoreArbitration.js` already uses for `close`'s own
 * write arbitration — see docs/reference/frontend-ui.md "Single arbitrated value per field").
 * A stale or never-timestamped store `close` falls through to the raw
 * `ohlc.close`, exactly as before this follow-up. The real behavioral
 * freshness-gating logic (not just this structural wiring check) is
 * covered in Vitest via a `new Function` extraction of the real
 * `_prevClose` block — `orderDepthPrevCloseFreshness.test.js` (same
 * pattern as `orderTicketAutoFillStaleness.test.js`).
 *
 * Run:
 *   npx playwright test e2e/order_depth_prev_close_canonical.spec.js \
 *   --project=chromium-desktop
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';

const SRC = readFileSync(
  new URL('../src/lib/order/OrderDepth.svelte', import.meta.url),
  'utf-8'
);

function sliceDerivedBlock(/** @type {string} */ name) {
  const re = new RegExp(`const ${name} = \\$derived(?:\\.by)?\\(`);
  const m = SRC.match(re);
  expect(m, `could not locate "const ${name} = $derived..." in OrderDepth.svelte`).toBeTruthy();
  const start = m.index;
  let depth = 0, i = start, seenOpen = false;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '(') { depth++; seenOpen = true; }
    else if (SRC[i] === ')') { depth--; if (seenOpen && depth === 0) { i++; break; } }
  }
  return SRC.slice(start, i);
}

test.describe('OrderDepth Prev-close canonical-store fix (2026-12-14)', () => {
  test('imports liveSnap from symbolStore.svelte.js and sessionBoundaryMs from symbolStoreArbitration.js', () => {
    expect(SRC).toMatch(/import\s*\{\s*liveSnap\s*\}\s*from\s*['"]\$lib\/data\/symbolStore\.svelte\.js['"]/);
    expect(SRC).toMatch(/import\s*\{\s*sessionBoundaryMs\s*\}\s*from\s*['"]\$lib\/data\/symbolStoreArbitration\.js['"]/);
  });

  test('_prevClose prefers the canonical liveSnap(symbol)?.close over the raw q.ohlc.close poll field', () => {
    const block = sliceDerivedBlock('_prevClose');
    expect(block).toMatch(/liveSnap\(symbol\)/);
    expect(block).toMatch(/q\?\.ohlc\?\.close/);
    // the store read must come first in source order (preferred branch).
    const storeIdx = block.indexOf('liveSnap(symbol)');
    const rawIdx = block.indexOf('q?.ohlc?.close');
    expect(storeIdx).toBeGreaterThan(-1);
    expect(rawIdx).toBeGreaterThan(-1);
    expect(storeIdx).toBeLessThan(rawIdx);
  });

  test('_prevClose gates the store close on close_ts >= sessionBoundaryMs() before trusting it', () => {
    const block = sliceDerivedBlock('_prevClose');
    expect(block).toMatch(/snap\?\.close_ts/);
    expect(block).toMatch(/sessionBoundaryMs\(\)/);
    // The session-freshness gate must guard the store read — the store
    // value is only used when the gate passed.
    const gateIdx = block.indexOf('sessionBoundaryMs()');
    const storeUseIdx = block.indexOf('snap?.close)');
    expect(gateIdx).toBeGreaterThan(-1);
    expect(storeUseIdx).toBeGreaterThan(-1);
    expect(gateIdx).toBeLessThan(storeUseIdx);
    // Pre-follow-up unguarded shape (no close_ts check at all) must be gone.
    expect(SRC).not.toMatch(/const store = symbol \? Number\(liveSnap\(symbol\)\?\.close\) : NaN;/);
  });

  test('the "Prev" chip template renders _prevClose, not a raw q.ohlc.close read', () => {
    const idx = SRC.indexOf('ot-depth-prev');
    expect(idx).toBeGreaterThan(-1);
    const near = SRC.slice(Math.max(0, idx - 300), idx + 100);
    expect(near).toMatch(/_prevClose/);
    expect(near).not.toMatch(/q\.ohlc\.close/);
  });
});
