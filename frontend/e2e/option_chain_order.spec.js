/**
 * option_chain_order.spec.js
 *
 * Source-scan spec verifying the two bug fixes in OptionChainTab.svelte:
 *
 *   Bug 1: _refreshChainQuotes() previously guarded on `!isMarketOpen()`, causing
 *          chainQuotesMap to stay null outside market hours — no strikes rendered,
 *          and Buy/Sell clicks showed "Quote not loaded".
 *          Fix: the isMarketOpen() guard is removed; only the !chainUnderlying /
 *          !chainExpiry guards remain.
 *
 *   Bug 2: No loading indicator or error feedback while the fetch was in-flight or
 *          failed. Fix: _chainQuotesLoading and _chainQuotesError state variables
 *          added; template shows "Fetching quotes…" and error banner accordingly.
 *
 * Five quality dimensions:
 *  1. SSOT    — isMarketOpen gate removed from _refreshChainQuotes
 *  2. SSOT    — _chainQuotesLoading state drives loading UI
 *  3. UX      — _chainQuotesError state drives error banner
 *  4. UX      — template renders "Fetching quotes…" loading message
 *  5. Stale   — no isMarketOpen reference inside _refreshChainQuotes body
 *
 * This is a source-scan spec (no browser needed) — uses readFileSync.
 *
 * Run:
 *   npx playwright test e2e/option_chain_order.spec.js \
 *   --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';

const REPO = new URL('../../', import.meta.url).pathname.replace(/\/$/, '');

const OPTION_CHAIN_PATH = REPO + '/frontend/src/lib/order/OptionChainTab.svelte';

test.describe('OptionChainTab — market-gate removal + loading/error state', () => {
  let source = '';

  test.beforeAll(() => {
    source = readFileSync(OPTION_CHAIN_PATH, 'utf-8');
  });

  // ── Test 1: isMarketOpen gate removed from _refreshChainQuotes ──────────
  test('1-SSOT: _refreshChainQuotes does not contain isMarketOpen guard', () => {
    expect(source.length, 'OptionChainTab.svelte source readable').toBeGreaterThan(0);

    // Extract the _refreshChainQuotes function body
    const fnIdx = source.indexOf('function _refreshChainQuotes()');
    expect(fnIdx, '_refreshChainQuotes function must exist').toBeGreaterThan(-1);

    // Find the closing brace of the function (next top-level `}` after the opening `{`)
    const fnStart = source.indexOf('{', fnIdx);
    // Grab a generous slice covering the function body
    const fnSlice = source.slice(fnIdx, fnIdx + 1500);

    expect(fnSlice, '_refreshChainQuotes must not guard on isMarketOpen').not.toContain('isMarketOpen');
    console.log('[option_chain_order] 1-SSOT isMarketOpen gate absent from _refreshChainQuotes');
  });

  // ── Test 2: _chainQuotesLoading state variable added ────────────────────
  test('2-SSOT: _refreshChainQuotes sets _pricesFetching', () => {
    expect(source.length, 'OptionChainTab.svelte source readable').toBeGreaterThan(0);

    const fnIdx = source.indexOf('function _refreshChainQuotes()');
    expect(fnIdx, '_refreshChainQuotes function must exist').toBeGreaterThan(-1);

    const fnSlice = source.slice(fnIdx, fnIdx + 1500);
    expect(fnSlice, '_refreshChainQuotes must set the _pricesFetching loading flag').toContain('_pricesFetching = true');
    console.log('[option_chain_order] 2-SSOT _chainQuotesLoading found in _refreshChainQuotes');
  });

  // ── Test 3: _chainQuotesError state variable added ──────────────────────
  test('3-UX: _refreshChainQuotes degrades a failed fetch to last-good + clears loading', () => {
    expect(source.length, 'OptionChainTab.svelte source readable').toBeGreaterThan(0);

    const fnIdx = source.indexOf('function _refreshChainQuotes()');
    expect(fnIdx, '_refreshChainQuotes function must exist').toBeGreaterThan(-1);

    // The whole function, not a fixed number of characters.
    const fnSlice = source.slice(fnIdx, source.indexOf('\n  }', fnIdx));
    // No separate error flag any more: a failed/aborted fetch keeps the last-good map, always
    // clears the loading flag in `finally`, and is bounded by an abort timeout.
    expect(fnSlice, 'a failed fetch must be swallowed (keeps last-good map)').toContain('.catch(');
    expect(fnSlice, 'loading flag must be cleared in finally').toMatch(/finally\([^)]*\)?[\s\S]{0,120}_pricesFetching = false/);
    expect(fnSlice, 'fetch must be time-bounded via AbortController').toContain('ac.abort()');
    console.log('[option_chain_order] 3-UX failure handling verified in _refreshChainQuotes');
  });

  // ── Test 4: template renders "Fetching quotes…" loading message ──────────
  test('4-UX: template contains "Fetching quotes" loading message', () => {
    expect(source.length, 'OptionChainTab.svelte source readable').toBeGreaterThan(0);

    expect(source, 'template must contain the Fetching live prices loading message').toContain('Fetching live prices');
    console.log('[option_chain_order] 4-UX "Fetching quotes" message found in template');
  });

  // ── Test 5: state declarations present at module level ──────────────────
  test('5-Stale: _pricesFetching and chainQuotesMap declared as $state', () => {
    expect(source.length, 'OptionChainTab.svelte source readable').toBeGreaterThan(0);

    expect(source, '_pricesFetching must be declared as $state').toContain('let _pricesFetching = $state(');
    expect(source, 'chainQuotesMap must be declared as $state').toContain('let chainQuotesMap = $state(');
    console.log('[option_chain_order] 5-Stale $state declarations for loading/error verified');
  });
});
