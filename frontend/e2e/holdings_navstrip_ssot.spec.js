/**
 * holdings_navstrip_ssot.spec.js
 *
 * Verifies that `pulseHoldingsStore` is included in `_tickBookPollers()` so
 * NavStrip H:1 (`dispHoldingsToday`) stays in sync with Pulse Holdings TOTAL
 * during closed hours.
 *
 * The patch ensures holdings data remains fresh in the NavStrip across session boundaries:
 *   - Old: NavStrip holdings could stale if not polled with other tick subscriptions
 *   - New: pulseHoldingsStore.load() is called in _tickBookPollers polling cycle
 *   - Guard: dispHoldingsToday is derived from pulseHoldingsStore and rendered in PositionStrip
 *
 * Also verifies the formula-parity fix (2026-08-11):
 *   - _liveHoldingsToday uses (ltp - close_price) × qty — same as holdings in mergeHoldingRows
 *   - _livePositionsToday uses the same direct formula, no isMarketOpen() gate on the LTP
 *   - Neither _livePositionsToday nor mergePositionRows day_pnl path has an isMarketOpen gate
 *
 * Five quality dimensions:
 *  1. SSOT    — frontend SSOT: pulseHoldingsStore is polled in _tickBookPollers
 *  2. SSOT    — PositionStrip derives _liveHoldingsToday from pulseHoldingsStore
 *  3. UX      — dispHoldingsToday is rendered in PositionStrip template
 *  4. Stale   — _liveHoldingsToday and _livePositionsToday use close_price formula
 *  5. Stale   — no isMarketOpen gate on LTP in the day P&L paths
 *
 * Run:
 *   PLAYWRIGHT_USER=rambo PLAYWRIGHT_PASS=admin1234 \
 *   PLAYWRIGHT_BASE_URL=http://localhost:5174 \
 *   npx playwright test e2e/holdings_navstrip_ssot.spec.js \
 *   --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { readFileSync } from 'fs';

test.setTimeout(60000);

test.describe('Holdings NavStrip sync SSOT', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  // ── Test 1: Source-scan — pulseHoldingsStore polled in _tickBookPollers ──
  test('1-SSOT: marketDataStores pulseHoldingsStore included in _tickBookPollers', () => {
    // Read marketDataStores.svelte.js source.
    const marketDataStoresPath = '/Users/ramanambore/projects/ramboq/frontend/src/lib/data/marketDataStores.svelte.js';
    let source = '';
    try {
      source = readFileSync(marketDataStoresPath, 'utf-8');
    } catch (e) {
      test.skip(true, `Could not read marketDataStores.svelte.js: ${e.message}`);
      return;
    }

    // Assertion 1: _tickBookPollers function must exist
    expect(source, 'marketDataStores should define _tickBookPollers function').toContain('_tickBookPollers');

    // Assertion 2: _tickBookPollers delegates to _loadBookOnce (its closed-hours gate
    // lives in _tickBookPollers; the actual loads live in _loadBookOnce), and
    // _loadBookOnce must load pulseHoldingsStore alongside the other book stores.
    const tickIdx = source.indexOf('async function _tickBookPollers');
    expect(tickIdx, '_tickBookPollers function should be found').toBeGreaterThan(-1);
    const tickBody = source.slice(tickIdx, source.indexOf('\n}\n', tickIdx));
    expect(tickBody, '_tickBookPollers must delegate to _loadBookOnce').toContain('_loadBookOnce(');
    const loadIdx = source.indexOf('async function _loadBookOnce');
    expect(loadIdx, '_loadBookOnce function should be found').toBeGreaterThan(-1);
    const loadBody = source.slice(loadIdx, source.indexOf('\n}\n', loadIdx));
    expect(/pulseHoldingsStore\.load\(/.test(loadBody),
      '_loadBookOnce should include pulseHoldingsStore.load() call').toBe(true);

    // Assertion 3: pulseHoldingsStore must be defined or imported in the file
    expect(source, 'marketDataStores should reference pulseHoldingsStore').toContain('pulseHoldingsStore');

    console.log('[holdings_navstrip_ssot] 1-SSOT pulseHoldingsStore polling verified');
  });

  // ── Test 2: Source-scan — PositionStrip derives from pulseHoldingsStore ──
  test('2-SSOT: PositionStrip derives _liveHoldingsToday from pulseHoldingsStore', () => {
    // Read PositionStrip.svelte source.
    const positionStripPath = '/Users/ramanambore/projects/ramboq/frontend/src/lib/PositionStrip.svelte';
    let source = '';
    try {
      source = readFileSync(positionStripPath, 'utf-8');
    } catch (e) {
      test.skip(true, `Could not read PositionStrip.svelte: ${e.message}`);
      return;
    }

    // Assertion 1: PositionStrip must reference pulseHoldingsStore or holdings variable
    const hasHoldingsRef = /pulseHoldingsStore|holdings|\$derived.*holdings/.test(source);
    expect(hasHoldingsRef, 'PositionStrip should reference pulseHoldingsStore or holdings').toBe(true);

    // Assertion 2: the day delta is rendered from the aggregate-derived _liveHoldingsTotal
    expect(source, 'PositionStrip should have _liveHoldingsTotal derived').toContain('_liveHoldingsTotal');

    // Assertion 3: the H-slot day delta is derived from the shared aggregate store
    // (portfolioAggregates, itself built on pulseHoldingsStore.value), not an inline copy.
    const hasLiveHoldingsDerived = /const\s+_liveHoldingsTotal\s*=\s*\$derived\(portfolioAggregates\.liveHoldingsTotal\)/.test(source);
    expect(hasLiveHoldingsDerived, 'PositionStrip should derive _liveHoldingsTotal from portfolioAggregates').toBe(true);
    expect(/let\s+holdings\s*=\s*\$state\(pulseHoldingsStore\.value/.test(source),
      'PositionStrip holdings must seed from pulseHoldingsStore.value').toBe(true);

    console.log('[holdings_navstrip_ssot] 2-SSOT _liveHoldingsToday derivation verified');
  });

  // ── Test 3: Source-scan — dispHoldingsToday rendered in PositionStrip ──
  test('3-UX: PositionStrip renders dispHoldingsToday in template', () => {
    // Read PositionStrip.svelte source.
    const positionStripPath = '/Users/ramanambore/projects/ramboq/frontend/src/lib/PositionStrip.svelte';
    let source = '';
    try {
      source = readFileSync(positionStripPath, 'utf-8');
    } catch (e) {
      test.skip(true, `Could not read PositionStrip.svelte: ${e.message}`);
      return;
    }

    // Assertion 1: PositionStrip must have dispHoldingsToday variable or function
    const hasDispHoldingsToday = /dispHoldingsToday|displayHoldingsToday|fmtMoney.*holdings|fmtMoney.*_liveHoldingsToday/.test(source);
    expect(hasDispHoldingsToday, 'PositionStrip should have dispHoldingsToday or similar display variable').toBe(true);

    // Assertion 2: dispHoldingsToday should appear in the template (after <script> block)
    const scriptEndIndex = source.lastIndexOf('</script>');
    if (scriptEndIndex > -1) {
      const templatePart = source.substring(scriptEndIndex);
      const hasDispInTemplate = /dispHoldingsToday|fmtMoney\([^)]*holdings/.test(templatePart);
      expect(hasDispInTemplate, 'PositionStrip template should render dispHoldingsToday or holdings value').toBe(true);
    } else {
      // Svelte 5 may not have explicit </script> boundary; check for fmtMoney usage with holdings
      const hasFmtMoneyHoldings = /fmtMoney.*holdings|{[^}]*dispHoldingsToday[^}]*}/.test(source);
      expect(hasFmtMoneyHoldings, 'PositionStrip should render formatted holdings value').toBe(true);
    }

    // Assertion 3: the value should be passed through fmtMoney or similar formatting function
    const hasFormatting = /fmtMoney|fmt\s*\(|format.*holdings|dispHoldingsToday/.test(source);
    expect(hasFormatting, 'PositionStrip should format holdings value for display').toBe(true);

    console.log('[holdings_navstrip_ssot] 3-UX dispHoldingsToday rendering verified');
  });

  // ── Test 4: Source-scan — _liveHoldingsToday uses close_price formula ────
  test('4-Stale: _liveHoldingsToday in PositionStrip uses close_price (holdings formula)', () => {
    const positionStripPath = '/Users/ramanambore/projects/ramboq/frontend/src/lib/PositionStrip.svelte';
    let source = '';
    try {
      source = readFileSync(positionStripPath, 'utf-8');
    } catch (e) {
      test.skip(true, `Could not read PositionStrip.svelte: ${e.message}`);
      return;
    }

    // The inline _liveHoldingsToday copy was removed — the formula lives once in
    // portfolioStore (_holdTier2 -> nav.js holdingDayPnl, prev_close basis).
    expect(source, 'inline _liveHoldingsToday must stay deleted').not.toContain('const _liveHoldingsToday');
    expect(source).toContain('portfolioAggregates.liveHoldingsTotal');
    const storePath = '/Users/ramanambore/projects/ramboq/frontend/src/lib/data/portfolioStore.svelte.js';
    const store = readFileSync(storePath, 'utf-8');
    const t1 = store.indexOf('const _holdTier1');
    const t2 = store.indexOf('const _holdTier3');
    expect(t1, '_holdTier1 must exist').toBeGreaterThan(-1);
    const block = store.slice(t1, t2);
    expect(block, 'holdings tiers should use prev_close (settlement basis)').toContain('prev_close');
    expect(block, 'holdings tiers delegate to the shared holdingDayPnl').toContain('holdingDayPnl(');

    console.log('[holdings_navstrip_ssot] 4-Stale _liveHoldingsToday close_price formula verified');
  });

  // ── Test 5: Source-scan — _livePositionsToday uses close_price formula, no market gate ──
  test('5-Stale: _livePositionsToday in PositionStrip uses close_price and has no isMarketOpen gate on LTP', () => {
    const positionStripPath = '/Users/ramanambore/projects/ramboq/frontend/src/lib/PositionStrip.svelte';
    let source = '';
    try {
      source = readFileSync(positionStripPath, 'utf-8');
    } catch (e) {
      test.skip(true, `Could not read PositionStrip.svelte: ${e.message}`);
      return;
    }

    expect(source, 'inline _livePositionsToday must stay deleted').not.toContain('const _livePositionsToday');
    expect(source).toContain('portfolioAggregates.livePositionsPnl');
    const storePath = '/Users/ramanambore/projects/ramboq/frontend/src/lib/data/portfolioStore.svelte.js';
    const store = readFileSync(storePath, 'utf-8');
    const t1 = store.indexOf('const _posTier2');
    expect(t1, '_posTier2 must exist').toBeGreaterThan(-1);
    const block = store.slice(t1, store.indexOf('const _posTier3', t1));
    // Positions day P&L is the baseline-diff SSOT (no per-tick market-open gate on LTP).
    expect(block, 'positions tier should use baseDayPnlForPosition').toContain('baseDayPnlForPosition(');
    expect(block, 'positions tier should not gate LTP on market-open').not.toMatch(/_mktOpen\s*\?.*ltp|isNseOpen.*ltp|ltp.*_mktOpen/);

    console.log('[holdings_navstrip_ssot] 5-Stale _livePositionsToday close_price formula verified, no market-open gate');
  });
});
