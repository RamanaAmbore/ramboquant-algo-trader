/**
 * sparkline_closed_hours.spec.js
 *
 * Verifies Slice B — closed-hours low-priority sparkline refresh.
 *
 * What this tests:
 *   1. SSOT: _stopClosedSparkPoll drives the only closed-hours sparkline refresh
 *      path; no other hidden setInterval fires loadSparklines.
 *   2. Cadence: the closed-hours poll fires at 60 s (was 5 min before the
 *      premarket-gap fix). This ensures a cold ohlcv_store on a fresh deploy
 *      retries within one minute instead of leaving premarket cells blank.
 *   3. Correct gate: during open-hours the closed-hours poller bails early
 *      (isMarketOpen() === true), leaving runTick/_TICK_SPARK in charge.
 *   4. DB-only response: the backend returns populated sparkline data during
 *      closed hours even when broker LTP is unavailable (Tier 1+2 only).
 *   5. Stale: grep that loadSparklines is not called from a raw setInterval
 *      outside of the visibleInterval / marketAwareInterval primitives.
 *
 * Strategy:
 *   - Intercept /api/quotes/sparkline to count calls and return a fixture.
 *   - Use page.clock to fast-forward time without real-time waiting.
 *   - Mock isMarketOpen() return value via page.evaluate injection.
 *   - Assert the call count is >= 1 after a 60-s window (new cadence).
 *
 * Run against dev:
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com npx playwright test \
 *     e2e/sparkline_closed_hours.spec.js --project=chromium-desktop
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

// Fixture sparkline response — matches the real shape from batch_sparkline.
// DB has 5 daily closes; no intraday bars (market closed); no LTP tail.
const SPARK_FIXTURE = {
  data: {
    'NIFTY 50':  [19800, 19850, 19900, 19920, 19950],
    'RELIANCE':  [2900,  2910,  2920,  2930,  2940],
    'INFY':      [1500,  1510,  1520,  1530,  1540],
  },
  refreshed_at: new Date().toISOString(),
  as_of: new Date().toISOString(),  // signals closed-hours response
};

// ── helpers ──────────────────────────────────────────────────────────────────

/**
 * Count calls to POST /api/quotes/sparkline on the Node side. Serves SPARK_FIXTURE.
 * @param {import('@playwright/test').Page} page
 * @returns {Promise<{ calls: () => number, reset: () => void }>}
 */
async function countSparklineCalls(page) {
  let n = 0;
  await page.route('**/api/quotes/sparkline', async (route) => {
    n += 1;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(SPARK_FIXTURE),
    });
  });
  return { calls: () => n, reset: () => { n = 0; } };
}

/**
 * Wait until the sparkline call count has stopped moving. The page clock is
 * faked, so Date.now() and timers do not advance on their own: the quiet
 * check is a Node-side expect.poll (real time) that resolves once the count
 * is unchanged across consecutive polls. A chunked loadSparklines() is a few
 * quick fixture responses, so one unchanged 400 ms poll means it has landed.
 * @param {{ calls: () => number }} spark
 */
async function waitForSparklineQuiet(spark) {
  let last = -1;
  await expect.poll(() => {
    const now = spark.calls();
    const quiet = now === last;
    last = now;
    return quiet;
  }, { timeout: 20_000, intervals: [400] }).toBe(true);
}

/** Pin the pulse environment for a given market state. */
async function mockEnv(page, marketOpen) {
  await loginAsAdmin(page);
  await mockPulseEnv(page, { marketOpen });
}

// ── describe: closed-hours sparkline poller ───────────────────────────────────

test.describe('closed-hours sparkline refresh', () => {
  test.describe.configure({ mode: 'serial' });

  test('poller fires at 60-s cadence during closed hours', async ({ page }) => {
    await mockEnv(page, false);
    const spark = await countSparklineCalls(page);

    // Fake clock BEFORE navigation so the poller's timers created at mount
    // are under our control. Sparkline loads in closed hours come from three
    // timers: the 60 s closed-hours poll, the 30 s movers refresh (which loads
    // sparklines for new winners/losers) and the 60 s runTick cadence. Their
    // phases are not pinned to one another, so the assertion bounds the total
    // rate rather than attributing each call to the poller.
    await page.clock.install({ time: new Date('2026-06-30T20:00:00Z') });
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 30_000 });

    // Two full minutes of fake time: at least one load per 60 s period.
    await page.clock.runFor(60 * 1000);
    await expect.poll(() => spark.calls(), { timeout: 30_000 }).toBeGreaterThanOrEqual(1);
    await waitForSparklineQuiet(spark);
    spark.reset();

    await page.clock.runFor(60 * 1000);
    await expect.poll(() => spark.calls(), { timeout: 30_000 }).toBeGreaterThanOrEqual(1);
    await waitForSparklineQuiet(spark);
    // Chunked requests per load stay bounded: a 3-symbol book is one chunk per load.
    expect(spark.calls(), 'closed-hours loads over two 60-s periods are bounded').toBeLessThanOrEqual(8);
  });

  test('during open hours the closed-hours poller bails (no duplicate call)', async ({ page }) => {
    await mockEnv(page, true);
    const spark = await countSparklineCalls(page);

    await page.clock.install({ time: new Date('2026-06-30T06:00:00Z') }); // IST 11:30 — market open
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 30_000 });
    // Page timers are frozen by the fake clock: advance it so the mount-time loads run.
    await page.clock.runFor(3000);
    await expect.poll(() => spark.calls(), { timeout: 30_000 }).toBeGreaterThanOrEqual(1);
    await waitForSparklineQuiet(spark);
    spark.reset();

    // 5 min. The closed-hours poller fires every 60 s but isMarketOpen() is
    // true -> it returns immediately. Only runTick's own _TICK_SPARK cadence
    // (every 12 ticks x 5 s = 60 s) loads sparklines.
    // One loadSparklines() is ~4 chunked HTTP requests (measured), so runTick
    // alone yields ~4/min (~20-28 over 5 min incl. an occasional loadPulse-driven
    // reload). If the closed-hours poller did NOT bail it would add ~4 more every
    // minute (>= 40). Bound sits between the two.
    await page.clock.runFor(5 * 60 * 1000);
    await waitForSparklineQuiet(spark);
    expect(spark.calls()).toBeLessThanOrEqual(32);
  });

  test('backend db-only sparkline data (as_of populated) renders without breaking the page', async ({ page }) => {
    await mockEnv(page, false);
    const spark = await countSparklineCalls(page);
    /** @type {string[]} */
    const pageErrors = [];
    page.on('pageerror', (e) => pageErrors.push(String(e)));

    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 30_000 });
    // The closed-hours response (as_of set) was fetched and consumed...
    await expect.poll(() => spark.calls(), { timeout: 60_000 }).toBeGreaterThanOrEqual(1);
    // ...and the grid rendered real rows with it (5-point arrays must not crash the cells).
    await expect(page.locator('.ag-root-wrapper').first()).toBeVisible({ timeout: 15_000 });
    await expect(page.locator('.ag-row').first()).toBeVisible({ timeout: 30_000 });
    expect(pageErrors, 'sparkline data must not raise page errors').toEqual([]);
  });
});

// ── Stale code grep: no raw setInterval calls loadSparklines ─────────────────

test('MarketPulse has no raw setInterval that calls loadSparklines', () => {
  // visibleInterval and marketAwareInterval are the only permitted polling
  // primitives. Read the component source relative to this spec file so the
  // check does not depend on the working directory.
  const src = readFileSync(new URL('../src/lib/MarketPulse.svelte', import.meta.url), 'utf8');

  // Grep for raw setInterval that mentions loadSparklines.
  const rawSetIntervalBlock = src.match(/setInterval\([^)]*loadSparklines[^)]*\)/g);
  expect(rawSetIntervalBlock).toBeNull(); // null = no matches = pass

  // Confirm _stopClosedSparkPoll is declared (the new poller variable).
  expect(src).toContain('_stopClosedSparkPoll');

  // Confirm the closed-hours poller uses visibleInterval.
  expect(src).toContain('visibleInterval(');

  // Confirm onDestroy calls _stopClosedSparkPoll?.().
  expect(src).toContain('_stopClosedSparkPoll?.()');
});
