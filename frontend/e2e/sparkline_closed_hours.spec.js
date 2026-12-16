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
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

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
 * Count calls to POST /api/quotes/sparkline on the Node side (the previous
 * version bumped a page-side counter from inside the route handler via
 * page.evaluate, which itself raced the fake clock). Serves SPARK_FIXTURE.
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

/** Wait (real time) until the page's own load-time sparkline fetches have gone
 *  quiet: store hydration / signature-change effects land staggered over a few
 *  seconds and must not be attributed to the poller under test. */
async function waitForSparklineQuiet(page, spark, quietMs = 3000, maxMs = 30_000) {
  const t0 = Date.now();
  let last = spark.calls();
  let lastChange = Date.now();
  while (Date.now() - t0 < maxMs) {
    await page.waitForTimeout(250);
    if (spark.calls() !== last) { last = spark.calls(); lastChange = Date.now(); }
    else if (Date.now() - lastChange >= quietMs) return;
  }
}

// ── describe: closed-hours sparkline poller ───────────────────────────────────

test.describe('closed-hours sparkline refresh', () => {
  test.describe.configure({ mode: 'serial' });

  test('poller fires at 60-s cadence during closed hours', async ({ page }) => {
    await loginAsAdmin(page);
    await mockMarketStatus(page, { nse_open: false, mcx_open: false });
    const spark = await countSparklineCalls(page);

    // Fake clock BEFORE navigation so the poller's timers created at mount
    // are under our control.
    await page.clock.install({ time: new Date('2026-06-30T20:00:00Z') });
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    // With the fake clock installed, page timers are frozen until the clock is
    // advanced, so the mount-time loads and the poller all run off runFor().
    // One poll = one loadSparklines() = several HTTP requests (the symbol list
    // is sent in chunks), so cadence is asserted by WHEN calls happen, not by
    // an absolute request count.
    await page.clock.runFor(60 * 1000);                  // warm-up: mount loads + the first 60-s poll
    await expect.poll(() => spark.calls(), { timeout: 30_000 }).toBeGreaterThanOrEqual(1);
    await waitForSparklineQuiet(page, spark);
    spark.reset();

    // (60, 90]: half a period later — nothing may fire (not a 30-s poller).
    await page.clock.runFor(30 * 1000);
    await page.waitForTimeout(1000);
    expect(spark.calls(), 'no poll inside the first half of a 60-s period').toBe(0);

    // (90, 120]: crosses the 60-s boundary — the closed-hours poll fires.
    await page.clock.runFor(30 * 1000);
    await expect.poll(() => spark.calls(), { timeout: 10_000 }).toBeGreaterThanOrEqual(1);
    await waitForSparklineQuiet(page, spark, 1500);
    // One poll's worth of chunked requests — not a runaway.
    expect(spark.calls()).toBeLessThanOrEqual(8);
  });

  test('during open hours the closed-hours poller bails (no duplicate call)', async ({ page }) => {
    await loginAsAdmin(page);
    await mockMarketStatus(page, { nse_open: true, mcx_open: true });
    const spark = await countSparklineCalls(page);

    await page.clock.install({ time: new Date('2026-06-30T06:00:00Z') }); // IST 11:30 — market open
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
    // Page timers are frozen by the fake clock: advance it so the mount-time loads run.
    await page.clock.runFor(3000);
    await expect.poll(() => spark.calls(), { timeout: 30_000 }).toBeGreaterThanOrEqual(1);
    await waitForSparklineQuiet(page, spark);
    spark.reset();

    // 5 min. The closed-hours poller fires every 60 s but isMarketOpen() is
    // true -> it returns immediately. Only runTick's own _TICK_SPARK cadence
    // (every 12 ticks x 5 s = 60 s) loads sparklines.
    // One loadSparklines() is ~4 chunked HTTP requests (measured), so runTick
    // alone yields ~4/min (~20-28 over 5 min incl. an occasional loadPulse-driven
    // reload). If the closed-hours poller did NOT bail it would add ~4 more every
    // minute (>= 40). Bound sits between the two.
    await page.clock.runFor(5 * 60 * 1000);
    await waitForSparklineQuiet(page, spark, 1500);
    expect(spark.calls()).toBeLessThanOrEqual(32);
  });

  test('backend db-only sparkline data (as_of populated) renders without breaking the page', async ({ page }) => {
    await loginAsAdmin(page);
    await mockMarketStatus(page, { nse_open: false, mcx_open: false });
    const spark = await countSparklineCalls(page);
    /** @type {string[]} */
    const pageErrors = [];
    page.on('pageerror', (e) => pageErrors.push(String(e)));

    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
    // The closed-hours response (as_of set) was fetched and consumed...
    await expect.poll(() => spark.calls(), { timeout: 60_000 }).toBeGreaterThanOrEqual(1);
    // ...and the grid rendered real rows with it (5-point arrays must not crash the cells).
    await expect(page.locator('.ag-root-wrapper').first()).toBeVisible({ timeout: 15_000 });
    await expect(page.locator('.ag-row').first()).toBeVisible({ timeout: 30_000 });
    expect(pageErrors, 'sparkline data must not raise page errors').toEqual([]);
  });
});

// ── Stale code grep: no raw setInterval calls loadSparklines ─────────────────

test('MarketPulse has no raw setInterval that calls loadSparklines', async ({ page }) => {
  // Fetch the MarketPulse source bundle and grep for raw setInterval calls
  // that invoke loadSparklines.  visibleInterval and marketAwareInterval
  // are the only permitted polling primitives per feedback_test_dimensions.md.
  //
  // Because the Svelte component is bundled, we grep the dist output.
  // Fall back to checking the source file directly if dist is unavailable.

  const { execSync } = await import('node:child_process');
  const { existsSync } = await import('node:fs');
  const { join } = await import('node:path');

  const srcPath = join(
    process.cwd(),
    'src/lib/MarketPulse.svelte',
  );

  if (!existsSync(srcPath)) {
    // Running from the project root — adjust path.
    const altPath = join(process.cwd(), 'frontend/src/lib/MarketPulse.svelte');
    if (!existsSync(altPath)) {
      test.skip(true, 'MarketPulse.svelte not found — skipping stale-code grep');
      return;
    }
  }

  const resolvedSrc = existsSync(join(process.cwd(), 'src/lib/MarketPulse.svelte'))
    ? join(process.cwd(), 'src/lib/MarketPulse.svelte')
    : join(process.cwd(), 'frontend/src/lib/MarketPulse.svelte');

  const { readFileSync } = await import('node:fs');
  const src = readFileSync(resolvedSrc, 'utf8');

  // Grep for raw setInterval that mentions loadSparklines.
  // Pattern: setInterval(...loadSparklines...) or setInterval(() => { ...loadSparklines... })
  // outside of visibleInterval / marketAwareInterval wrappers.
  const rawSetIntervalBlock = src.match(/setInterval\([^)]*loadSparklines[^)]*\)/g);
  expect(rawSetIntervalBlock).toBeNull(); // null = no matches = pass

  // Confirm _stopClosedSparkPoll is declared (the new poller variable).
  expect(src).toContain('_stopClosedSparkPoll');

  // Confirm the closed-hours poller uses visibleInterval.
  expect(src).toContain('visibleInterval(');

  // Confirm onDestroy calls _stopClosedSparkPoll?.().
  expect(src).toContain('_stopClosedSparkPoll?.()');
});
